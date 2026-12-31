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
Data Operations and File Upload for RocketRide Client.

This module provides data handling capabilities including sending text data,
uploading files, and streaming data to RocketRide pipelines. Use these functions
to feed data into your pipelines for processing, analysis, and AI operations.

Key Features:
- Send text or binary data to running pipelines
- Upload files with progress tracking and parallel transfers
- Stream data using pipes for large datasets
- Support for various file formats and MIME types
- Server failures raised as ``PipeException``, with the server's message and code

Usage:
    # Send simple text data
    run = await client.use(filepath="text_processor.json")
    token = run["token"]
    result = await client.send(token, "Process this text")

    # Upload multiple files
    files = ["document1.pdf", "data.csv", "image.png"]
    results = await client.send_files(files, token)

    # Stream large dataset
    pipe = await client.pipe(token, mimetype="text/csv")
    await pipe.open()
    await pipe.write(csv_chunk1)
    await pipe.write(csv_chunk2)
    final_result = await pipe.close()
"""

import os
import json
import time
import asyncio
import mimetypes
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union
from ..core import DAPClient, PipeException
from ..core import constants
from ..core.constants import FEATURE_ONE_FRAME, FEATURE_STREAM, STREAM_EVENT, SUBMIT_INLINE_MAX
from ..types import PIPELINE_RESULT, PipelineTraceLevel, UPLOAD_RESULT


# The trace id and token sizes a write's header is sized for (client.ts WRITE_HEADER_*_BYTES)
_WRITE_HEADER_TRACE_ID_BYTES = 64
_WRITE_HEADER_TOKEN_BYTES = 64


def cancelled_error(unconfirmed: bool = False) -> PipeException:
    """
    The error a cancelled call raises when the SDK itself ends it (its signal set, its cancel answered or not).

    The class and code a cancel the server accepted answers with, so a caller classifies every
    cancel alike.

    Args:
        unconfirmed: The server did not answer the cancel in time (``CANCEL_ANSWER_MS``, or the
            client's ``request_timeout``): the message says so.

    Returns:
        A ``PipeException`` whose ``code`` is ``TASK_CANCELLED``.
    """
    if unconfirmed:
        message = 'The request was cancelled; the server did not confirm the cancel'
    else:
        message = 'The request was cancelled'
    return PipeException({'success': False, 'code': 'TASK_CANCELLED', 'message': message})


class DataMixin(DAPClient):
    """
    Provides data operations for the RocketRide client.

    This mixin adds the ability to send data to running pipelines, upload files,
    and stream large datasets. It handles both simple data sending and complex
    multi-file uploads with progress tracking.

    Data operations name a control by its control id (the ``token`` a
    ``use()``/``submit()`` result returns) - you first start a pipeline with
    client.use(), then send data to it using the methods in this class.

    Key Capabilities:
    - Send text or binary data to pipelines
    - Upload single or multiple files with progress tracking
    - Stream data using pipes for large datasets
    - Automatic file type detection and MIME type handling
    - Parallel file transfers for better performance
    - Progress events for monitoring uploads

    This is automatically included when you use RocketRideClient, so you can
    call methods like client.send() and client.send_files() directly.
    """

    class DataPipe:
        """
        Streaming data pipe for sending large datasets to RocketRide pipelines.

        Use DataPipe when you need to send data in multiple chunks, stream
        large files, or have real-time data feeding requirements. Pipes provide
        more control than the simple send() method.

        The pipe works by:
        1. Opening a connection to the pipeline
        2. Writing data in chunks as needed
        3. Closing the pipe to get final results

        Example:
            # Stream CSV data in chunks
            pipe = await client.pipe(token, mimetype="text/csv")
            async with pipe:  # Automatically opens and closes
                for chunk in csv_chunks:
                    await pipe.write(chunk.encode())
            # Results available after pipe closes
        """

        def __init__(
            self,
            client,
            token: str,
            objinfo: Dict[str, Any] = None,
            mime_type: str = None,
            provider: str = None,
            on_sse=None,
            params: Dict[str, Any] = None,
            pipeline_trace_level: Optional[PipelineTraceLevel] = None,
        ):
            """
            Create a new data pipe (usually called via client.pipe()).

            Args:
                client: The RocketRide client instance
                token: The control id (a ``use()``/``submit()`` result's
                    ``token``) of the control receiving the data, or an
                    address, bare or rooted (``@<team>/...``,
                    ``=team/<tid>/...``), the open resolves (its answer's
                    control id then names the pipe on every later frame)
                objinfo: Optional metadata about the data
                mime_type: MIME type of data (e.g., "text/csv", "application/json")
                provider: Optional provider specification
                on_sse: Optional async callback(type: str, data: dict) called for each SSE
                        event emitted by the pipeline node for this specific pipe
                params: Per-call parameter values by public name; they ride
                        the open, the one door every per-call value enters by
                pipeline_trace_level: The trace level of this pipe's transaction
                        (open, writes, close): 'none', 'metadata', 'summary' or
                        'full'. It rides the open and the engine binds the pipe
                        at it, so the request's flow events follow it even on an
                        engine shared by every caller of a published pipeline.
                        None uses the control's own level
            """
            self._client = client
            self._token = token
            self._params = dict(params) if params else None
            self._pipeline_trace_level = pipeline_trace_level
            self._objinfo = objinfo or {}
            self._mime_type = mime_type or 'application/octet-stream'
            self._provider = provider
            self._pipe_id = None
            self._trace_id = None
            self._opened = False
            self._closed = False
            self._on_sse = on_sse
            # The next frame's place in this pipe's stream (write_streamed)
            self._stream_seq = 0
            # One write of the pipe at a time (_one_write); made on first use, in the loop that writes
            self._write_lock: Optional[asyncio.Lock] = None
            # The cancel a write_streamed() cancelled with its task sent on its own: the close waits for its answer
            self._pending_cancel: Optional[asyncio.Future] = None
            # A cancel of the pipe's request has gone, or is on its way: the SDK's own cleanup sends no second one
            self._cancel_sent = False
            # The cancel request still out: a cancel() called meanwhile waits for its answer, and sends no second frame
            self._cancel_out: Optional[asyncio.Future] = None

        def _one_write(self) -> 'asyncio.Lock':
            """
            The lock a whole write of this pipe holds, from its first frame to its last answer.

            A pipe's writes reach the pipeline in the order they were called.
            Two calls that overlap (``asyncio.gather`` over one pipe) would
            otherwise interleave: the frames of two streamed writes share the
            pipe's numbering, so the frame that ends one would end a value
            holding frames of both. The close holds it too, so it is sent
            after every write called before it.

            Returns:
                The pipe's write lock.
            """
            if self._write_lock is None:
                self._write_lock = asyncio.Lock()
            return self._write_lock

        @property
        def is_opened(self) -> bool:
            """Check if the pipe is currently open for writing."""
            return self._opened

        @property
        def pipe_id(self) -> Optional[int]:
            """Get the slot the server assigned to this pipe (reused across bindings)."""
            return self._pipe_id

        @property
        def trace_id(self) -> Optional[str]:
            """
            The request tree this pipe started, as the wire names it (``nodeId.engineId.n``).

            Never reused: every event of this request (flow, SSE) carries it.
            Opaque to callers.
            """
            return self._trace_id

        def _binding_args(self) -> Dict[str, Any]:
            """
            The binding every frame after the open names: the slot, and the request tree the open answered with.

            The server hands a slot out again once its pipe ends (an idle reap
            included) and never reuses a tree, so naming the tree makes a frame
            from a pipe that already ended fail with the server's error instead
            of reaching the request that took the slot.

            Returns:
                ``{'pipeId': ..., 'traceId': ...}``; no ``traceId`` before the open answered with one.
            """
            # The slot always; the tree once the open answered with it
            named: Dict[str, Any] = {'pipeId': self._pipe_id}
            if self._trace_id is not None:
                named['traceId'] = self._trace_id
            return named

        async def open(self) -> 'DataMixin.DataPipe':
            """
            Open the pipe for data transmission.

            Must be called before writing data. The server assigns a unique
            pipe ID and prepares to receive your data.

            Returns:
                self: The opened pipe instance for method chaining

            Raises:
                RuntimeError: If the pipe is already opened.
                PipeException: If the server rejects the open request.

            Example:
                pipe = await client.pipe(token, mimetype="text/plain")
                await pipe.open()
                # Now ready to write data
            """
            if self._opened:
                raise RuntimeError('Pipe already opened')

            pipe_session = getattr(self._client, '_sse_pipe_session', 0)
            request = self._client.build_request(
                'rrext_process',
                arguments={
                    'subcommand': 'open',
                    'object': self._objinfo,
                    'mimeType': self._mime_type,
                    'provider': self._provider,
                    **({'params': self._params} if self._params else {}),
                    **(
                        {'pipelineTraceLevel': self._pipeline_trace_level}
                        if self._pipeline_trace_level is not None
                        else {}
                    ),
                },
                token=self._token,
            )

            response = await self._client.request(request)

            if self._client.did_fail(response):
                # A message that is not a string (a malformed answer) is raised as its text, and a
                # falsey one such as 0 is kept: only an absent or empty message takes the default below
                message = response.get('message')
                message = '' if message is None else str(message)

                # The server's message stays the message: an application may show
                # it to an end user. The developer checklist rides along as `hint`
                # (PipeException.hint), and `code` classifies the failure.
                response = dict(response)
                response['message'] = message or 'Failed to open a data pipe.'
                response['hint'] = (
                    'Common causes:\n'
                    "- Pipeline isn't running (wrong token or task terminated)\n"
                    '- Pipeline source must be chat, webhook, or dropper\n'
                    '- MIME type doesn\'t match the source lane (try `mime_type="text/plain"`)\n'
                )
                raise PipeException(response)

            body = response.get('body', {})
            self._pipe_id = body.get('pipeId')
            self._trace_id = body.get('traceId')
            self._opened = True

            # The open answers with the control it opened on: a pipe opened by
            # an address names that control's id on every later frame (the
            # server takes a control id only once the pipe is open)
            if body.get('controlId'):
                self._token = body['controlId']

            # If an SSE callback was provided, register it under the request
            # tree: the slot is reused by the next binding once this pipe
            # closes, the traceId never is. A server that names one-frame
            # requests delivers a tree's events to the connection that opened
            # it, whatever that connection subscribed to, so no subscription
            # is sent; any other server narrows a subscription by slot
            if self._on_sse is not None and self._pipe_id is not None and self._trace_id is not None:
                if not self._client._one_frame():
                    # Set before the await: the server can have stored the entry even when the request fails
                    self._subscribed = True
                    await self._client.set_events(self._token, ['SSE'], pipe_id=self._pipe_id)
                self._client._register_sse_pipe(self._trace_id, self._on_sse, session=pipe_session)

            return self

        async def write(self, buffer: bytes) -> None:
            """
            Write data to the pipe.

            Can be called multiple times to send data in chunks. Data must
            be bytes - convert strings using .encode() first.

            Args:
                buffer: Data to send (must be bytes, not string)

            Raises:
                RuntimeError: If the pipe is not opened.
                PipeException: If the server reports a write failure.
                ValueError: If buffer is not bytes

            Example:
                await pipe.write(b"First chunk of data")
                await pipe.write("Second chunk".encode())
                await pipe.write(json.dumps(data).encode())
            """
            if not self._opened:
                raise RuntimeError('Pipe not opened')

            if not isinstance(buffer, bytes):
                raise ValueError('Buffer must be bytes')

            request = self._client.build_request(
                'rrext_process',
                arguments={
                    'subcommand': 'write',
                    **self._binding_args(),
                    'data': buffer,
                },
                token=self._token,
            )

            # After the pipe's earlier writes: a streamed write still sending its frames ends first
            async with self._one_write():
                response = await self._client.request(request)

            if self._client.did_fail(response):
                msg = response.get('message') or 'Failed to write to a data pipe.'
                response = dict(response)
                response['message'] = msg
                raise PipeException(response)

        async def _write_part(self, buffer: bytes, last: bool) -> None:
            """
            Write one piece of a streamed write whose whole is not in hand, and wait for its answer.

            ``write_streamed`` cuts a buffer it has. This is for a body read as
            it arrives (the server's data endpoints): each piece is one
            acknowledged frame of the pipe's stream, so nothing is kept here,
            and the piece that ends the streamed write says so (``streamEnd``).
            A lane that takes one value per write gets the pieces as one value
            then; any other gets each piece as it comes. A close before the
            last piece fails, and commits nothing.

            For one writer at a time: another write of the pipe between two
            pieces would land inside the value. Only for a server that names
            ``FEATURE_STREAM`` in its ``serverFeatures``.

            Args:
                buffer: The piece (bytes); empty for an end that comes after the last piece.
                last: Whether the streamed write ends with this piece.

            Raises:
                RuntimeError: If the pipe is not opened.
                PipeException: If the server reports a write failure, for this piece or one before it.
            """
            if not self._opened:
                raise RuntimeError('Pipe not opened')
            async with self._one_write():
                arguments = {
                    'subcommand': 'write',
                    **self._binding_args(),
                    'streamSeq': self._stream_seq,
                    'data': buffer,
                }
                if last:
                    arguments['streamEnd'] = True
                self._stream_seq += 1
                request = self._client.build_request('rrext_process', arguments=arguments, token=self._token)
                response = await self._client.request(request)
            if self._client.did_fail(response):
                failed = dict(response)
                failed['message'] = response.get('message') or 'Failed to write to a data pipe.'
                raise PipeException(failed)

        async def write_streamed(self, buffer: bytes) -> None:
            """
            Write data to the pipe as a stream: frames sent one after another, acknowledged by the window.

            The buffer goes out in frames of
            ``STREAM_CHUNK`` bytes. ``STREAM_WINDOW`` of them travel as
            ``rrext_write_stream`` events, which have no response; the next is an
            ordinary acknowledged ``write``; and so on, the last frame always a
            ``write``. Every frame names its place in the pipe's stream
            (``streamSeq``), so the task puts them in order whatever order they
            arrive in. A ``write`` is answered once every frame before it has
            reached the pipeline, with the first error any of them hit. The last
            ``write`` says the streamed write ends with it (``streamEnd``): a
            lane that takes one value per write (JSON, a question) gets the
            buffer as one value then, so each call is one write to the pipeline
            and keeps its place among the pipe's other writes.

            The sender does not stop at a window's edge: it sends the ``write``
            and goes on with the next window, and waits only while
            ``STREAM_ACKS_OUTSTANDING`` writes are unanswered. Every
            acknowledgement is in before this returns.

            Only for a server that names ``FEATURE_STREAM`` in its ``serverFeatures``.

            One write of a pipe runs at a time: a call made while another write of
            the pipe is still out starts when that one has ended, so two streamed
            writes never mix their frames.

            A stream that does not finish (a refused frame, a timeout, the caller's own
            cancellation) leaves frames that are part of an object, not the object. The
            server finishes no such object: a ``close()`` on a streamed write it did not
            take whole fails. The SDK also asks it to cancel the pipe's request, as a
            best effort: a refusal of the cancel is ignored, and no cancel goes when
            one of the pipe has already gone (a ``cancel()``, or the call's signal).
            The write's error is raised once the cancel has answered (within the
            client's ``request_timeout``). When the caller's own task is cancelled,
            its cancellation is raised at once and the cancel is sent on its own; a
            later ``close()`` waits for that cancel's answer before it is sent.

            Args:
                buffer: Data to send (bytes).

            Raises:
                RuntimeError: If the pipe is not opened.
                PipeException: If the server reports a write failure, for any frame.
                ValueError: If buffer is not bytes.
            """
            if not self._opened:
                raise RuntimeError('Pipe not opened')
            if not isinstance(buffer, bytes):
                raise ValueError('Buffer must be bytes')

            # The stream's settings are read at the call, so a caller can set them per run
            chunk = max(1, int(constants.STREAM_CHUNK))
            window = max(0, int(constants.STREAM_WINDOW))
            outstanding = max(1, int(constants.STREAM_ACKS_OUTSTANDING))

            def check(response: Dict[str, Any]) -> None:
                if self._client.did_fail(response):
                    failed = dict(response)
                    failed['message'] = response.get('message') or 'Failed to write to a data pipe.'
                    raise PipeException(failed)

            # Frames are views of the caller's buffer: nothing is copied to cut it
            view = memoryview(buffer)
            total = len(view)
            acks: List['asyncio.Future'] = []
            # After the pipe's earlier writes, and held until this one's last answer is in
            lock = self._one_write()
            await lock.acquire()
            try:
                since_ack = 0
                for offset in range(0, max(total, 1), chunk):
                    piece = view[offset : offset + chunk]
                    seq = self._stream_seq
                    self._stream_seq += 1
                    last = offset + chunk >= total

                    if last or since_ack >= window:
                        # The acknowledged write of this window: sent, and answered later. The last
                        # one says the streamed write ends with it
                        arguments = {'subcommand': 'write', **self._binding_args(), 'streamSeq': seq, 'data': piece}
                        if last:
                            arguments['streamEnd'] = True
                        request = self._client.build_request('rrext_process', arguments=arguments, token=self._token)
                        acks.append(asyncio.ensure_future(self._client.request(request)))
                        since_ack = 0
                        # Wait only while too many acknowledgements are out
                        while len(acks) >= outstanding and not last:
                            check(await acks.pop(0))
                    else:
                        event = self._client.build_event(
                            STREAM_EVENT,
                            body={'token': self._token, **self._binding_args(), 'streamSeq': seq, 'data': piece},
                        )
                        # Within the client's request_timeout: a server that stops reading holds the send
                        await self._client._send_within(event)
                        since_ack += 1

                # Every acknowledgement, in order: the first failure is the stream's
                while acks:
                    check(await acks.pop(0))
            except BaseException as interrupted:
                # A failure leaves no request of this stream running unobserved
                for ack in acks:
                    ack.cancel()
                # What arrived is part of the object, not the object: the request is cancelled, so
                # the close that releases the pipe commits nothing. Once only: a cancel of the pipe
                # that has already gone (the caller's signal) is the one, and one still out is joined
                # (cancel() sends no second frame) and waited for as this one would be. The stream's
                # own error is the one raised, whatever the cancel answers
                if not self._cancel_sent or self._cancel_out is not None:
                    if isinstance(interrupted, asyncio.CancelledError):
                        # The caller's task is ending and cannot wait here: the cancel is sent on its own,
                        # and the close waits for its answer
                        self._cancel_sent = True
                        task = asyncio.ensure_future(self._cancel_interrupted())
                        task.add_done_callback(lambda done: done.cancelled() or done.exception())
                        self._pending_cancel = task
                    else:
                        # Its answer is awaited (within the client's request timeout), and the error raised then
                        await self._cancel_interrupted()
                raise
            finally:
                lock.release()

        async def _cancel_interrupted(self) -> None:
            """Cancel the pipe's request after a stream that did not finish; a refusal changes nothing."""
            try:
                await self.cancel()
            except Exception:
                pass  # The pipe may already have ended; the stream's own error is what the caller gets

        async def _close_interrupted(self, cancelling: Optional[asyncio.Future] = None) -> None:
            """
            Cancel and close the pipe after a send that stopped; cleanup errors change nothing.

            Args:
                cancelling: A cancel of the pipe already sent, waited for instead of sending another.
            """
            # No second cancel: one already sent is waited for, and a failed streamed write's own
            # cancel is waited for by the close
            if cancelling is not None:
                await asyncio.gather(cancelling, return_exceptions=True)
            elif not self._cancel_sent:
                await self._cancel_interrupted()
            try:
                await self.close()
            except Exception:
                pass  # Ignore cleanup errors

        async def close(self) -> PIPELINE_RESULT:
            """
            Close the pipe and get the processing results.

            Must be called after finishing data transmission to signal
            completion and retrieve the pipeline's output. After an accepted
            ``cancel()``, ``close()`` raises ``PipeException`` code
            ``TASK_CANCELLED`` instead of returning a result; it still releases
            the pipe.

            The close takes its turn among the pipe's writes: called while a
            write of the pipe is still out (a write on another task, or one not
            awaited), it is sent once that write has ended, so it never reaches
            the server ahead of the write's data. It waits for as long as the
            write does; ``cancel()`` is how a caller ends a write that does not
            return. When that write failed, the close is still sent, to release
            the pipe, and answers as the server left the object: a streamed
            write that did not finish has cancelled the pipe's request (the close
            is sent once that cancel has answered), so the close raises
            ``PipeException`` code ``TASK_CANCELLED``; the write's own error goes
            to whoever awaits the write. A close cancelled while
            it still waits for that write (``asyncio.wait_for`` over it, say)
            has sent nothing: the pipe stays open, and the caller closes or
            cancels it again.

            Returns:
                Dict: Results from processing the data you sent

            Raises:
                PipeException: If the server reports a failure while finalizing
                    the pipe; ``code`` is ``TASK_CANCELLED`` after an accepted
                    cancel (the object counts as failed), which includes the
                    cancel a failed streamed write sends.

            Example:
                pipe = await client.pipe(token, mimetype="text/csv")
                await pipe.open()
                await pipe.write(csv_data.encode())
                results = await pipe.close()
                print(f"Processed {results['records_count']} records")
            """
            if not self._opened or self._closed:
                return {}

            # Whether the close request went out: only a sent close ends the pipe's binding on the server
            sent = False
            try:
                request = self._client.build_request(
                    'rrext_process',
                    arguments={
                        'subcommand': 'close',
                        **self._binding_args(),
                    },
                    token=self._token,
                )

                # After the pipe's writes: a close sent while a write is still out would reach the
                # server before the write's data, which answers it for an object with nothing in it
                async with self._one_write():
                    # A streamed write cancelled with its task sent its cancel on its own: the close
                    # follows that cancel's answer, so it finishes nothing
                    if self._pending_cancel is not None:
                        await asyncio.wait({self._pending_cancel})
                        self._pending_cancel = None
                    sent = True
                    response = await self._client.request(request)

                if self._client.did_fail(response):
                    msg = response.get('message') or 'Failed to close a data pipe.'
                    response = dict(response)
                    response['message'] = msg
                    raise PipeException(response)

                return response.get('body', {})

            finally:
                # A close given up before it was sent left the server's pipe bound: the pipe stays open
                # (and its SSE callback registered) so the caller can close or cancel it again
                if sent:
                    self._closed = True

                    # Unregister the SSE callback, and the subscription an older server needed
                    if self._on_sse is not None and self._pipe_id is not None and self._trace_id is not None:
                        self._client._unregister_sse_pipe(self._trace_id)
                        if getattr(self, '_subscribed', False):
                            self._subscribed = False
                            try:
                                await self._client.set_events(self._token, [], pipe_id=self._pipe_id)
                            except Exception:
                                pass  # Best-effort cleanup

        async def cancel(self) -> None:
            """
            Cancel the request this pipe is running.

            Sets a flag on the pipe inside the engine. The ``write()`` (or
            ``tool()``) in flight fails at the next node boundary with a
            ``PipeException`` whose ``code`` is ``TASK_CANCELLED``; a node in
            the middle of its own work finishes that step first. The pipe
            stays open: call ``close()`` afterwards to release it. After an
            accepted cancel, ``close()`` finishes nothing (what the pipe still
            held is dropped, and no node's close-time work completes the
            object) and raises a ``PipeException`` whose ``code`` is
            ``TASK_CANCELLED``. A cancel is accepted until the engine's close
            pass begins: while ``close()`` frames the end of the object and
            while the nodes' flush pass runs (where a text body is worked on,
            and the nodes finish their output), it still lands. A cancel sent
            once the close pass has begun is refused with a ``PipeException``
            saying it is too late, because a node may already have committed
            the object, and ``close()`` then returns the object's result as
            usual. Work a node finished before the
            cancel landed is not undone. Cancelling a pipe with nothing in
            flight makes its next write fail at once. This is how a caller stops a
            request: neither the SDK nor the server adds a deadline of its own
            (a ``request_timeout`` configured on the client still applies, as
            the caller's own bound). Cancellation is cooperative: a node in the
            middle of its step finishes it first, and a cancel that arrives
            while the LAST node runs lets that write complete. A ``cancel()``
            called while another cancel of the pipe is still out sends no
            second frame: it waits for that cancel's answer and ends as it does.
            The answer is waited for within the client's ``request_timeout``,
            or ``CANCEL_ANSWER_MS`` (30 s) when the client has none; past it
            the cancel raises ``asyncio.TimeoutError``.

            Raises:
                RuntimeError: If the pipe is not open.
                PipeException: If the server refuses the cancel, among others
                    because it is too late: the engine's close pass has begun
                    (the flush pass before it still takes a cancel).

            Example:
                async def bounded(pipe, data, seconds):
                    writer = asyncio.create_task(pipe.write(data))
                    try:
                        done, _ = await asyncio.wait({writer}, timeout=seconds)
                        if not done:
                            await pipe.cancel()
                        return await writer
                    finally:
                        # The writer is observed on every path, a refused
                        # cancel included, and the pipe is always closed
                        if not writer.done():
                            writer.cancel()
                        await asyncio.gather(writer, return_exceptions=True)
                        await pipe.close()
            """
            if not self._opened or self._closed:
                raise RuntimeError('Pipe not opened')

            # A cancel of this pipe still out is the one: this call waits for its answer, and no second frame goes
            if self._cancel_out is None:
                # From here the cancel goes: the SDK's own cleanup of this pipe sends no second one
                self._cancel_sent = True
                request = self._client.build_request(
                    'rrext_process',
                    arguments={
                        'subcommand': 'cancel',
                        **self._binding_args(),
                    },
                    token=self._token,
                )
                # Its answer is waited for within the client's request timeout, or CANCEL_ANSWER_MS without one
                self._cancel_out = asyncio.ensure_future(
                    self._client.request(request, timeout=self._client._cancel_timeout())
                )
                self._cancel_out.add_done_callback(self._cancel_answered)

            # Shielded: a caller cancelled while it waits leaves the cancel running for the others, and observed
            response = await asyncio.shield(self._cancel_out)

            if self._client.did_fail(response):
                msg = response.get('message') or 'Failed to cancel a data pipe.'
                response = dict(response)
                response['message'] = msg
                raise PipeException(response)

        def _cancel_answered(self, cancel: 'asyncio.Future') -> None:
            """
            End the pipe's cancel request: a later ``cancel()`` sends a frame of its own, and the outcome is retrieved.

            Args:
                cancel: The cancel request, done.
            """
            self._cancel_out = None
            # Retrieved here: when every waiter was cancelled, nobody else reads how it ended
            if not cancel.cancelled():
                cancel.exception()

        async def tool(self, *, tool: str, node_id: str = '', input: dict = None) -> Any:
            """
            Invoke a @tool_function on a pipeline node using this pipe.

            The call reuses this pipe's existing pipeline instance, avoiding the
            overhead of borrowing a new one from the pool.

            Args:
                tool: Name of the @tool_function to invoke.
                node_id: Target node ID.  When empty the call broadcasts to all
                    tool-lane nodes; the first node that owns the tool handles it.
                input: Arguments forwarded to the tool function.

            Returns:
                The tool's return value (typically a dict).

            Raises:
                RuntimeError: If the pipe is not open.
            """
            if not self._opened:
                raise RuntimeError('Pipe is not open')

            request = self._client.build_request(
                'rrext_process',
                arguments={
                    'subcommand': 'tool',
                    'tool': tool,
                    'nodeId': node_id,
                    'input': input or {},
                    **self._binding_args(),
                },
                token=self._token,
            )

            response = await self._client.request(request)

            if self._client.did_fail(response):
                msg = response.get('message') or f'Tool "{tool}" invocation failed.'
                response = dict(response)
                response['message'] = msg
                raise PipeException(response)

            body = response.get('body', {})
            return body.get('result')

        async def __aenter__(self):
            """Enter async context manager - automatically opens pipe."""
            return await self.open()

        async def __aexit__(self, exc_type, exc_val, exc_tb):
            """Exit async context manager - automatically closes pipe."""
            await self.close()

    def __init__(self, **kwargs):
        """Initialize data operations."""
        super().__init__(**kwargs)

    @staticmethod
    def _objinfo_with_size(objinfo: Dict[str, Any] = None, size: int = 0) -> Dict[str, Any]:
        """Return objinfo with size set; never 0 (parse filter skips "empty")."""
        out = dict(objinfo) if objinfo else {}
        out['size'] = size if size else 1
        return out

    async def pipe(
        self,
        token: str,
        objinfo: Dict[str, Any] = None,
        mime_type: str = None,
        provider: str = None,
        on_sse=None,
        params: Dict[str, Any] = None,
        pipeline_trace_level: Optional[PipelineTraceLevel] = None,
    ) -> DataPipe:
        r"""
        Create a data pipe for streaming operations.

        Use pipes when you need to send data in multiple chunks, stream large
        files, or have real-time data feeding requirements. Pipes give you more
        control than the simple send() method.

        Args:
            token: The control id (a ``use()``/``submit()`` result's ``token``) to send data to,
                or an address, bare or rooted (``@<team>/...``, ``=team/<tid>/...``),
                the open resolves the way ``submit()`` resolves a name
            objinfo: Optional metadata about your data (e.g., {"name": "my_data.csv"})
            mime_type: MIME type of your data (``application/octet-stream`` when not
                given: a pipe is opened before any data is written, so there is nothing
                here to detect from -- unlike ``send()``, which has the payload)
            provider: Optional provider specification
            params: Per-call parameter values by public name (the pipeline's
                ``parameters`` map); an unknown name is refused by the server
            pipeline_trace_level: The trace level of the pipe's transaction
                ('none', 'metadata', 'summary' or 'full'); it rides the open and
                the engine binds the pipe at it. None uses the control's own level

        Returns:
            DataPipe: A pipe object for streaming data

        Example:
            # Basic pipe usage
            pipe = await client.pipe(token, mime_type="text/csv")
            await pipe.open()
            await pipe.write(csv_header.encode())
            for row in csv_rows:
                await pipe.write(f"{row}\n".encode())
            results = await pipe.close()

            # Using context manager (recommended)
            async with await client.pipe(token, mime_type="application/json") as pipe:
                await pipe.write(json.dumps(data1).encode())
                await pipe.write(json.dumps(data2).encode())
                results = await pipe.close()
            # Results available after context exits
        """
        return self.DataPipe(
            self,
            token=token,
            objinfo=objinfo,
            mime_type=mime_type,
            provider=provider,
            on_sse=on_sse,
            params=params,
            pipeline_trace_level=pipeline_trace_level,
        )

    async def send(
        self,
        token: str,
        data: Union[str, bytes],
        objinfo: Dict[str, Any] = None,
        mimetype: str = None,
        on_sse=None,
        params: Dict[str, Any] = None,
        signal: Optional[asyncio.Event] = None,
    ) -> PIPELINE_RESULT:
        """
        Send data to a running pipeline.

        This is the simple way to send data when you have all the data ready
        at once. For streaming or multiple chunks, use pipe() instead.

        The data is sent to the control named by the control id, processed
        according to the pipeline's configuration, and results are returned.

        Args:
            token: The control id (a ``use()``/``submit()`` result's ``token``) to send data to,
                or an address, bare or rooted (``@<team>/...``, ``=team/<tid>/...``),
                the open resolves the way ``submit()`` resolves a name
            data: Your data as string or bytes to process
            objinfo: Optional metadata about the data (e.g., {"name": "data.txt"})
            mimetype: MIME type of the data. Not given, a str is sent as ``text/plain``
                and bytes as ``application/octet-stream``

            params: Per-call parameter values by public name (the pipeline's
                ``parameters`` map); an unknown name is refused by the server
            signal: Cancels the request when it is set, as on ``submit()`` by token: one
                cancel frame for the one request, ``cancel()`` for a pipe, and the call waits
                for that cancel's answer, not the request's: landed, or not answered within the
                client's ``request_timeout`` (30 s, ``CANCEL_ANSWER_MS``, without one: the error
                then says the server did not confirm the cancel), ``PipeException`` code
                ``TASK_CANCELLED`` is raised and the request's own answer is dropped; refused (too
                late to stop), the request's answer is the result. A pipe's releasing close goes on
                a task of its own. Already set, nothing is sent and that ``PipeException`` is raised.
        Returns:
            Dict: Results from processing your data

        Raises:
            ValueError: If data is not string or bytes
            PipeException: If the server rejects the underlying pipe open/write/close; code
                ``TASK_CANCELLED`` when ``signal`` was already set or its cancel landed or went unanswered.

        Example:
            # Send text data
            run = await client.use(filepath="text_analyzer.json")
            result = await client.send(run["token"], "Analyze this text for sentiment")
            print(f"Sentiment: {result['sentiment']}")

            # Send JSON data
            import json
            data = {"name": "John", "age": 30}
            result = await client.send(
                run["token"],
                json.dumps(data),
                mimetype="application/json"
            )

            # Send binary data
            with open("data.bin", "rb") as f:
                binary_data = f.read()
            result = await client.send(run["token"], binary_data, mimetype="application/octet-stream")
        """
        # Convert string to bytes if needed
        if isinstance(data, str):
            buffer = data.encode('utf-8')
            # The documented detection, finally done. A string with no mimetype opened the
            # pipe as application/octet-stream -- the pipe's own default, for data nothing
            # has looked at -- so a node that branches on text took the branch for bytes,
            # and the one call shape where the type is not a guess was the one that
            # guessed wrong: a str IS text, and this method has just encoded it as UTF-8.
            # Bytes keep the octet-stream default, because there nothing can be detected
            # without reading the payload.
            mimetype = mimetype or 'text/plain'
        elif isinstance(data, bytes):
            buffer = data
        else:
            raise ValueError('data must be either a string or bytes')

        # A small payload goes in ONE request: the server opens, writes and
        # closes for it (a streamed pipe is three round trips for the same
        # result). A larger payload, and a server that does not name the
        # request among its features, keep the pipe below
        if len(buffer) <= SUBMIT_INLINE_MAX and self._one_frame():
            return await self._process(
                token, self._objinfo_with_size(objinfo, len(buffer)), mimetype, buffer, params, on_sse, signal=signal
            )

        # Any other payload goes through a pipe of its own
        return await self._send_through_pipe(token, buffer, objinfo, mimetype, on_sse, params, signal=signal)

    async def _send_through_pipe(
        self,
        token: str,
        buffer: bytes,
        objinfo: Optional[Dict[str, Any]],
        mimetype: Optional[str],
        on_sse,
        params: Optional[Dict[str, Any]],
        pipeline_trace_level: Optional[PipelineTraceLevel] = None,
        signal: Optional[asyncio.Event] = None,
    ) -> PIPELINE_RESULT:
        """
        Send a whole payload through a temporary pipe: open, write (streamed to a server that takes it), close.

        Args:
            token: The control id, or an address the open resolves.
            buffer: The payload.
            objinfo: The object info; its size is set from the payload.
            mimetype: The MIME type; None is the pipe's own default.
            on_sse: async ``callback(type, data)`` for the pipe's SSE events, or None.
            params: Per-call parameter values by public name.
            pipeline_trace_level: The trace level the open binds the pipe at; None is the control's own.
            signal: Cancels the pipe's request when it is set: ``cancel()`` once, while the pipe
                is open, and that cancel's answer decides. Landed, or not answered within the
                client's ``request_timeout`` (``CANCEL_ANSWER_MS`` without one), the call raises at
                once: the write's or the close's own answer is dropped, and the close that releases
                the pipe goes on a task of its own (a loop that ends as soon as the call returns,
                as ``asyncio.run`` does, may never send it; the server releases the pipe when the
                connection closes).
                Refused (too late: the close pass has begun), it is logged and the pipe's own
                answers decide. Set during the open (no pipe to name before it answers), no data
                is written: the cancel goes once the open has answered, and the call raises once
                the cancel has answered. After a failed open, write or close, the close that
                releases the pipe is still under the signal: a cancel that lands or goes
                unanswered ends the call ``TASK_CANCELLED`` without that close's answer; a refused
                one leaves the failure as the call's error. The caller's task cancelled: its
                cancellation is raised at once, and the cancel and the close go on their own; with
                the open still out, they go on a task of their own once it has answered.

        Returns:
            The close body.

        Raises:
            PipeException: The server refused the open, a write or the close; code
                ``TASK_CANCELLED`` when ``signal`` was already set (nothing is sent), was set
                during the open (nothing is written) or its cancel landed or went unanswered.
        """
        # A signal already set: nothing is sent
        if signal is not None and signal.is_set():
            raise cancelled_error()

        # Create and use a temporary pipe for the data, bound at the caller's trace level
        pipe = await self.pipe(
            token,
            self._objinfo_with_size(objinfo, len(buffer)),
            mimetype,
            on_sse=on_sse,
            params=params,
            pipeline_trace_level=pipeline_trace_level,
        )

        # The signal cancels the pipe's request once, and only while the pipe is open: before the open
        # has answered there is no pipe to name, so a signal set during the open is acted on once it has
        cancelling: Optional[asyncio.Future] = None

        async def cancel_quietly() -> str:
            """Cancel the pipe; how the server answered: ``landed``, ``refused`` or ``unanswered``."""
            try:
                await pipe.cancel()
                return 'landed'
            except PipeException as err:
                # Refused, among others as too late (the close pass has begun): the pipe's own answers decide
                self.debug_message(f'Cancel of a data pipe refused: {err}')
                return 'refused'
            except Exception as err:
                if not pipe.is_opened or pipe._closed:
                    # The pipe ended meanwhile: its close has answered, and that answer decides
                    return 'refused'
                # No answer (its time ran out, the connection went): the call ends cancelled, unconfirmed
                self.debug_message(f'Cancel of a data pipe not answered: {err}')
                return 'unanswered'

        def cancel_pipe() -> Optional[asyncio.Future]:
            nonlocal cancelling
            # One cancel of the pipe, whichever is seen first: the signal, or the caller's own
            # cancellation; none when the pipe has sent its own (a streamed write that did not finish)
            if cancelling is None and pipe.is_opened and not pipe._closed and not pipe._cancel_sent:
                cancelling = asyncio.ensure_future(cancel_quietly())
            return cancelling

        async def cancel_lands(cancel: Optional[asyncio.Future]) -> bool:
            """
            Wait for a cancel's answer (left running, and observed, when the caller is cancelled meanwhile).

            Returns:
                True when the call ends cancelled (the cancel landed, or went unanswered: then ``unconfirmed``).
            """
            nonlocal unconfirmed
            if cancel is None:
                return False
            await asyncio.wait({cancel})
            unconfirmed = cancel.result() == 'unanswered'
            return cancel.result() != 'refused'

        async def write_and_close() -> PIPELINE_RESULT:
            """The payload, then the close that answers for it."""
            # A server that says it takes streamed writes (FEATURE_STREAM in its login answer)
            # gets the payload as a stream of frames; any other, one write of the whole payload
            if self._streams() and len(buffer) > constants.STREAM_CHUNK:
                await pipe.write_streamed(buffer)
            else:
                await pipe.write(buffer)
            return await pipe.close()

        def release_sse() -> None:
            """Ended cancelled: the call's SSE callback goes now, not when the close that releases the pipe answers."""
            if on_sse is not None and pipe.trace_id is not None:
                self._unregister_sse_pipe(pipe.trace_id)

        async def release_once_open() -> None:
            """The open a cancelled caller left answers: the pipe it opened is cancelled, then closed (nothing went)."""
            await asyncio.wait({opening})
            if not opening.cancelled() and opening.exception() is None and pipe.is_opened:
                await pipe._close_interrupted(cancel_pipe())

        watcher = asyncio.ensure_future(signal.wait()) if signal is not None else None
        work: Optional[asyncio.Future] = None
        # The cancel went unanswered: the call's error says the server did not confirm it
        unconfirmed = False
        # Waited for, never awaited: a caller cancelled while the open is out leaves the open to answer,
        # and the pipe it opens is then released on a task of its own
        opening = asyncio.ensure_future(pipe.open())
        try:
            await asyncio.wait({opening})
            opening.result()
            if signal is not None and signal.is_set():
                # Set while the open was out: no data goes, and the call ends once the cancel has answered
                await cancel_lands(cancel_pipe())
            else:
                work = asyncio.ensure_future(write_and_close())
                # Waited for, never awaited: a cancellation of the caller's task does not reach the work, so the
                # branch below still finds the pipe open (a close in flight included) and cancels it first
                await asyncio.wait({work} if watcher is None else {work, watcher}, return_when=asyncio.FIRST_COMPLETED)
                # Set while the write or the close is out: one cancel, and its answer decides. Landed (or not
                # answered), the call ends cancelled; refused, the pipe's own answers do
                if work.done() or not await cancel_lands(cancel_pipe()):
                    await asyncio.wait({work})
                    return work.result()

        except asyncio.CancelledError:
            # The caller's task is ending and cannot wait here: cancel and close on their own. The cancel is
            # the one already sent (the signal's), else one sent now through cancel_pipe(). With the open
            # still out, both wait for its answer
            if not opening.done():
                task = asyncio.ensure_future(release_once_open())
                task.add_done_callback(lambda done: done.cancelled() or done.exception())
            elif pipe.is_opened and not pipe._closed:
                task = asyncio.ensure_future(pipe._close_interrupted(cancel_pipe()))
                task.add_done_callback(lambda done: done.cancelled() or done.exception())
            raise
        except Exception:
            # The open, the write or the close failed. The close that releases the pipe stays under the signal,
            # through the same one cancel: landed or unanswered, the call ends cancelled without that close's
            # answer; refused, the close is waited for and the failure raised
            if pipe.is_opened and not pipe._closed:
                cleanup = asyncio.ensure_future(pipe.close())
                cleanup.add_done_callback(lambda done: done.cancelled() or done.exception())
                try:
                    await asyncio.wait(
                        {cleanup} if watcher is None else {cleanup, watcher}, return_when=asyncio.FIRST_COMPLETED
                    )
                    if not cleanup.done() and await cancel_lands(cancel_pipe()):
                        release_sse()
                        raise cancelled_error(unconfirmed) from None
                    await asyncio.wait({cleanup})
                except asyncio.CancelledError:
                    # The caller's task ended during the cleanup: the close in flight is cancelled once, on its own
                    cancel_pipe()
                    raise
            raise
        finally:
            # On every path: an event reused by the caller's next call is watched by nothing of this one
            if watcher is not None:
                watcher.cancel()
            if work is not None:
                # Ended cancelled: the write's or the close's own answer is dropped, its outcome retrieved
                if not work.done():
                    work.cancel()
                work.add_done_callback(lambda done: done.cancelled() or done.exception())

        # Cancelled: the call ends now, and the close that releases the pipe goes on its own, after the cancel
        # (a cancelled pipe's close finishes nothing); the call's SSE callback goes now
        release_sse()
        task = asyncio.ensure_future(pipe._close_interrupted(cancelling))
        task.add_done_callback(lambda done: done.cancelled() or done.exception())
        raise cancelled_error(unconfirmed)

    def _cancel_timeout(self) -> float:
        """
        How long, in ms, the SDK waits for the server's answer to a cancel.

        Returns:
            The client's ``request_timeout``, or ``CANCEL_ANSWER_MS`` (read now) when it has none.
        """
        return self._request_timeout if self._request_timeout is not None else constants.CANCEL_ANSWER_MS

    def _max_json_upload_bytes(self, token: str) -> int:
        """
        The largest ``.json`` file ``send_files`` sends: it goes in one write (``client.ts``'s ``maxJsonBytes``).

        A server that takes streamed writes takes one value up to the transport limit; any other
        takes one WebSocket message, so the write's header comes off that limit.

        Args:
            token: The task token the write carries.

        Returns:
            int: The size limit in bytes.
        """
        if self._streams():
            return constants.CONST_WS_MAX_SIZE
        largest = 2**53 - 1
        header = json.dumps(
            {
                'type': 'request',
                'seq': largest,
                'command': 'rrext_process',
                'arguments': {
                    'subcommand': 'write',
                    'pipeId': largest,
                    'traceId': 'x' * _WRITE_HEADER_TRACE_ID_BYTES,
                    'token': token.ljust(_WRITE_HEADER_TOKEN_BYTES, 'x'),
                },
            }
        ).encode('utf-8')
        return constants.CONST_WS_MAX_SIZE - len(header) - 1

    def _refuse_oversized_json(self, filepath: str, size: int, token: str) -> None:
        """
        Refuse a ``.json`` upload over ``_max_json_upload_bytes`` before anything is sent.

        Raises:
            ValueError: The file is over the limit; the error names both sizes.
        """
        limit = self._max_json_upload_bytes(token)
        if size > limit:
            raise ValueError(
                f'JSON upload "{filepath}" is {size} bytes; maximum supported JSON upload size is {limit} bytes'
            )

    def _streams(self) -> bool:
        """
        Whether the connected server takes streamed writes (``write_streamed``).

        Returns:
            bool: True when the server named ``FEATURE_STREAM`` at this login.
        """
        connected = getattr(self, '_connect_result', None) or {}
        return FEATURE_STREAM in (connected.get('serverFeatures') or ())

    def _one_frame(self) -> bool:
        """
        Whether the connected server runs a whole small request in one ``process`` frame.

        It says so in its login answer (``serverFeatures`` of the connect result,
        which a disconnect clears). Such a server numbers its request trees and delivers a tree's
        SSE events to the connection that opened it, stamped with the
        request's own number. A server that does not say so gets a pipe
        (open, write, close) and the pipe's own SSE subscription.

        Returns:
            bool: True when the server named the feature at this login.
        """
        connected = getattr(self, '_connect_result', None) or {}
        return FEATURE_ONE_FRAME in (connected.get('serverFeatures') or ())

    async def _process(
        self,
        token: str,
        objinfo: Optional[Dict[str, Any]],
        mimetype: Optional[str],
        buffer: bytes,
        params: Optional[Dict[str, Any]] = None,
        on_sse=None,
        pipeline_trace_level: Optional[PipelineTraceLevel] = None,
        signal: Optional[asyncio.Event] = None,
    ) -> Dict[str, Any]:
        """
        Send a whole small payload in one ``process`` request: what a pipe's open, write and close do together.

        The request's SSE events reach ``on_sse`` by the request's own
        number: the callback is registered under it before the request is
        sent, and the server stamps the number on this connection's copy of
        each event (``requestSeq``), so none is missed while the request runs.

        Args:
            token: The control id, or an address the server resolves as an open does.
            objinfo: The object info as the pipe's open would send it.
            mimetype: The MIME type; None is ``application/octet-stream``, the pipe's own default.
            buffer: The payload.
            params: Per-call parameter values by public name.
            on_sse: async ``callback(type, data)`` for the request's SSE events, or None.
            pipeline_trace_level: The trace level the request's pipe is bound at, as a pipe's open
                carries it; None is the control's own.
            signal: Cancels the request when it is set while the request is out: one cancel frame
                naming the request's ``seq`` (``_cancel_process``), never resent, whose answer
                decides (``_request_cancellable``).

        Only for a server that names the request among its ``serverFeatures`` (``_one_frame``).

        Returns:
            The close body.

        Raises:
            PipeException: The server refused the request or the pipeline failed it; code
                ``TASK_CANCELLED`` when ``signal`` was already set (nothing is sent) or its cancel landed
                or went unanswered.
        """
        # A signal already set: nothing is sent
        if signal is not None and signal.is_set():
            raise cancelled_error()

        request = self.build_request(
            'rrext_process',
            arguments={
                'subcommand': 'process',
                'object': objinfo if objinfo is not None else {},
                'mimeType': mimetype or 'application/octet-stream',
                **({'params': params} if params else {}),
                **({'pipelineTraceLevel': pipeline_trace_level} if pipeline_trace_level is not None else {}),
                'data': buffer,
            },
            token=token,
        )
        seq = request.get('seq')
        if on_sse is not None and isinstance(seq, int):
            self._register_sse_request(seq, on_sse)
        try:
            response = await self._request_cancellable(request, token, signal)
        finally:
            if on_sse is not None and isinstance(seq, int):
                self._unregister_sse_request(seq)
        if not self.did_fail(response):
            return response.get('body', {})
        message = response.get('message')
        message = '' if message is None else str(message)
        response = dict(response)
        response['message'] = message or 'Failed to process the data.'
        raise PipeException(response)

    async def _request_cancellable(
        self, request: Dict[str, Any], token: Optional[str], signal: Optional[asyncio.Event]
    ) -> Dict[str, Any]:
        """
        Send a one-frame request and wait for its answer, unless ``signal`` cancels it first.

        A ``process`` request, or a ``submit`` (``rrext_submit``): the server holds both under
        the ``seq`` they were sent with. When ``signal`` is set while the request is out, one
        cancel names the request's ``seq`` (``_cancel_process``) and its answer is awaited,
        not the request's: landed, or not answered within the client's ``request_timeout``,
        the call raises ``TASK_CANCELLED`` and the request's own answer, whenever it comes, is
        dropped; refused (the request had ended or its close pass had begun), the request's
        answer is awaited and returned. The caller's task cancelled while the request is out (an
        ``asyncio.wait_for`` running out), with a signal or without one, is a cancel too, as on
        the pipe path: its cancellation is raised at once, and the same one cancel goes on its
        own, unless the signal's has already gone. The watch on ``signal`` ends with the request,
        on every path.

        Args:
            request: The request, numbered by ``build_request``.
            token: The token it is sent with, or None (a submit by name carries none).
            signal: The caller's cancel signal, or None.

        Returns:
            The server's answer to the request.

        Raises:
            PipeException: Code ``TASK_CANCELLED`` when ``signal`` is already set (nothing is sent),
                or its cancel landed or went unanswered.
            asyncio.CancelledError: The caller's task was cancelled; the request's cancel has gone.
        """
        # Set since the caller's own check (an on_trace callback can set it): nothing is sent
        if signal is not None and signal.is_set():
            raise cancelled_error()

        seq = request.get('seq')
        pending = asyncio.ensure_future(self.request(request))
        watcher = asyncio.ensure_future(signal.wait()) if signal is not None else None
        cancel: Optional[asyncio.Future] = None
        try:
            if watcher is not None:
                await asyncio.wait({pending, watcher}, return_when=asyncio.FIRST_COMPLETED)
                # Set while the request is out: one cancel, naming the request's number, and its answer
                # decides; a request that has already answered is not cancelled
                if not pending.done() and isinstance(seq, int):
                    cancel = asyncio.ensure_future(self._cancel_process(token, seq))
                    # Not cancelled with the caller: a caller cancelled meanwhile leaves it running, observed
                    await asyncio.wait({cancel})
                    if cancel.result() != 'refused':
                        raise cancelled_error(unconfirmed=cancel.result() == 'unanswered')
            return await pending
        except asyncio.CancelledError:
            # The caller's task is ending with the request unanswered (a cancelled request is one the
            # caller's cancellation reached before its answer): the server would run it on for nobody.
            # The task cannot wait, so the cancel goes on its own; one only, the signal's when it has gone
            unanswered = not pending.done() or pending.cancelled()
            if cancel is None and unanswered and isinstance(seq, int):
                cancel = asyncio.ensure_future(self._cancel_process(token, seq))
            raise
        finally:
            if watcher is not None:
                watcher.cancel()
            # Ended cancelled: the request's own answer is dropped, and its outcome retrieved
            if not pending.done():
                pending.cancel()
            pending.add_done_callback(lambda done: done.cancelled() or done.exception())
            if cancel is not None:
                # A cancel nobody waits for any more (the caller's task was cancelled) is still observed
                cancel.add_done_callback(lambda done: done.cancelled() or done.exception())

    async def _cancel_process(self, token: Optional[str], seq: int) -> str:
        """
        Ask the server to cancel a one-frame request that is still out, by its number, and say how it answered.

        A ``process`` request or a ``submit``: the cancel names no pipe, and the server finds the
        request by ``requestSeq`` among this connection's pending requests of this caller,
        whichever command it came as. It is sent once and never resent, and its answer waited for
        within the client's ``request_timeout``, or ``CANCEL_ANSWER_MS`` without one. A refusal
        means the request had already ended or its close pass had begun, so the request answers
        with its result; it is logged.

        Args:
            token: The token the request was sent with, or None (the server does not use it for this cancel).
            seq: The ``seq`` the request was sent under.

        Returns:
            ``landed``; ``refused``; or ``unanswered`` (its time ran out, the connection went).
        """
        try:
            request = self.build_request(
                'rrext_process', arguments={'subcommand': 'cancel', 'requestSeq': seq}, token=token
            )
            response = await self.request(request, timeout=self._cancel_timeout())
        except Exception as err:
            self.debug_message(f'Cancel of request {seq} not answered: {err}')
            return 'unanswered'
        if self.did_fail(response):
            self.debug_message(f'Cancel of request {seq} refused: {response.get("message") or ""}')
            return 'refused'
        return 'landed'

    async def send_files(
        self,
        files: List[
            Union[
                str,
                Tuple[str, Optional[Dict[str, Any]]],
                Tuple[str, Optional[Dict[str, Any]], Optional[str]],
            ]
        ],
        token: str,
        max_concurrent: int = 5,
    ) -> UPLOAD_RESULT:
        """
        Upload multiple files to a pipeline with progress tracking.

        Efficiently uploads files using parallel transfers with automatic
        progress events. Files are processed concurrently for better performance.

        Each file can be specified as:
        - Just a file path: "/path/to/file.pdf"
        - File path with metadata: ("/path/to/file.pdf", {"category": "document"})
        - File path with metadata and MIME type: ("/path/to/file.pdf", {"name": "doc"}, "application/pdf")

        Args:
            files: List of files to upload (see formats above)
            token: The control id (a ``use()``/``submit()`` result's ``token``) to upload files to,
                or an address, bare or rooted (``@<team>/...``, ``=team/<tid>/...``),
                the open resolves the way ``submit()`` resolves a name
            max_concurrent: Most files uploading at once, a positive integer (default 5)

        Returns:
            List[Dict]: Upload results for each file with status, timing, and processing results

        Raises:
            ValueError: If files list is empty, file paths invalid, token missing,
                or max_concurrent is not a positive integer
            FileNotFoundError: If any specified file doesn't exist
            RuntimeError: If API key is not configured

        Example:
            # Simple file upload
            files = [
                "document1.pdf",
                "data.csv",
                "report.docx"
            ]
            results = await client.send_files(files, token)

            for result in results:
                if result['action'] == 'complete':
                    print(f"✓ Uploaded {result['filepath']} in {result['upload_time']:.2f}s")
                else:
                    print(f"✗ Failed {result['filepath']}: {result['error']}")

            # Upload with metadata
            files = [
                ("financial_report.pdf", {"department": "finance", "year": 2024}),
                ("sales_data.csv", {"type": "quarterly_data"}, "text/csv")
            ]
            results = await client.send_files(files, token)

        Progress Events:
            If you've configured event handling, you'll receive progress events:
            - 'open': File upload starting
            - 'write': Data being transferred (with bytes sent/total)
            - 'close': File upload completing
            - 'complete': File successfully processed
            - 'error': Upload or processing failed

        Tips for Large Uploads:
            - Use specific MIME types for better processing
            - Add descriptive metadata to help with organization
            - Monitor progress events for user feedback
            - At most max_concurrent files upload at once
        """
        # Fixed chunk size for optimal performance
        chunk_size = 1024 * 1024  # 1MB

        # Validate inputs
        if not files:
            raise ValueError('Files list cannot be empty')

        if not token or not isinstance(token, str):
            raise ValueError('Token must be a non-empty string')

        if isinstance(max_concurrent, bool) or not isinstance(max_concurrent, int) or max_concurrent < 1:
            raise ValueError('max_concurrent must be a positive integer')

        if not self._apikey:
            raise RuntimeError('API key is required for file uploads')

        # Normalize file entries to (filepath, objinfo, mimetype) tuples
        normalized_files = []
        for entry in files:
            if isinstance(entry, str):
                # Just filepath - auto-detect MIME type and use filename
                filepath = entry
                filename = Path(filepath).name
                objinfo = {'name': filename}
                mimetype = mimetypes.guess_type(filepath)[0] or 'application/octet-stream'
            elif isinstance(entry, tuple):
                if len(entry) == 2:
                    # (filepath, objinfo)
                    filepath, objinfo = entry
                    if objinfo is None:
                        filename = Path(filepath).name
                        objinfo = {'name': filename}
                    mimetype = mimetypes.guess_type(filepath)[0] or 'application/octet-stream'
                elif len(entry) == 3:
                    # (filepath, objinfo, mimetype)
                    filepath, objinfo, mimetype = entry
                    if objinfo is None:
                        filename = Path(filepath).name
                        objinfo = {'name': filename}
                    if mimetype is None:
                        mimetype = mimetypes.guess_type(filepath)[0] or 'application/octet-stream'
                else:
                    raise ValueError(f'Invalid tuple length for entry: {entry}')
            else:
                raise ValueError(f'Invalid file entry type: {type(entry)}')

            # Validate file exists
            if not os.path.isfile(filepath):
                raise ValueError(f'File not found: {filepath}')

            normalized_files.append((filepath, objinfo, mimetype))

        results = [None] * len(normalized_files)

        async def send_upload_event(body: Dict[str, Any]) -> None:
            """Send upload progress event through the event system."""
            try:
                event_message = {
                    'event': 'apaevt_status_upload',
                    'body': body,
                    'seq': 0,
                    'type': 'event',
                }

                if self._caller_on_event:
                    await self._call_user(self._caller_on_event, event_message)

            except Exception as e:
                self.debug_message(f'Error sending upload event: {e}')

        async def upload_file(index: int, filepath: str, objinfo: Dict[str, Any], mimetype: str) -> None:
            """
            Upload a single file - straightforward linear process:
            1. Wait for pipe to become available (server handles queuing)
            2. Transfer data
            3. Close pipe
            4. Send status update
            """
            start_time = time.time()
            bytes_sent = 0
            pipe = None
            file_exception = None
            close_result = None

            try:
                # Get file size for progress tracking
                file_size = os.path.getsize(filepath)

                # A .json file goes in one write (Step 3): one the transport would refuse is refused
                # here, before any pipe opens or byte is sent, as client.ts sendFiles does
                is_json = mimetype.split(';', 1)[0].strip().lower() == 'application/json'
                payload = b''
                if is_json:
                    self._refuse_oversized_json(filepath, file_size, token)
                    # Read the bytes now, at most one past the limit, so a file that grew since
                    # its size was read is refused before its pipe opens and is never read whole
                    limit = self._max_json_upload_bytes(token)
                    with open(filepath, 'rb') as f:
                        payload = f.read(limit + 1)
                        if len(payload) > limit:
                            self._refuse_oversized_json(
                                filepath, max(len(payload), os.fstat(f.fileno()).st_size), token
                            )
                    # The pipe's size and the progress events give the bytes that go out
                    file_size = len(payload)

                # Step 1: Create and open pipe (waits for server to allocate)
                pipe = await self.pipe(token, self._objinfo_with_size(objinfo, file_size), mimetype)
                self.debug_message(f'Opening pipe for {filepath}')
                await pipe.open()
                self.debug_message(f'Pipe {pipe.pipe_id} opened for {filepath}')

                # Step 2: Send status update AFTER we have the pipe
                await send_upload_event(
                    {
                        'action': 'open',
                        'filepath': filepath,
                        'file_size': file_size,
                    }
                )

                # Step 3: Transfer data. JSON is one value: the server's json
                # lane parses each write on its own, so a .json file goes in one
                # write (a stream of frames on a server that takes them), never
                # in chunk_size pieces; one over the transport limit is refused
                if is_json:
                    if payload:
                        if self._streams() and len(payload) > constants.STREAM_CHUNK:
                            await pipe.write_streamed(payload)
                        else:
                            await pipe.write(payload)
                        bytes_sent += len(payload)
                        await send_upload_event(
                            {
                                'action': 'write',
                                'filepath': filepath,
                                'bytes_sent': bytes_sent,
                                'file_size': file_size,
                            }
                        )
                else:
                    with open(filepath, 'rb') as f:
                        while True:
                            chunk = f.read(chunk_size)
                            if not chunk:
                                break

                            await pipe.write(chunk)
                            bytes_sent += len(chunk)

                            # Send progress event
                            await send_upload_event(
                                {
                                    'action': 'write',
                                    'filepath': filepath,
                                    'bytes_sent': bytes_sent,
                                    'file_size': file_size,
                                }
                            )

                # Step 4: Close pipe and get result
                await send_upload_event(
                    {
                        'action': 'close',
                        'filepath': filepath,
                        'bytes_sent': bytes_sent,
                        'file_size': file_size,
                    }
                )

                close_result = await pipe.close()
                self.debug_message(f'Pipe {pipe.pipe_id} closed for {filepath}')

            except Exception as e:
                file_exception = e
                self.debug_message(f'Error uploading {filepath}: {e}')
                # A write the server or the transport refused leaves the pipe open: close it
                if pipe is not None and pipe.is_opened:
                    try:
                        await pipe.close()
                    except Exception:
                        pass  # Ignore cleanup errors

            # Calculate upload time
            upload_time = time.time() - start_time

            # Send final status
            event_body = {
                'action': 'complete' if file_exception is None else 'error',
                'filepath': filepath,
                'bytes_sent': bytes_sent,
                'file_size': os.path.getsize(filepath) if os.path.exists(filepath) else 0,
                'upload_time': upload_time,
                'result': close_result,
            }

            if file_exception is not None:
                event_body['error'] = str(file_exception)

            try:
                await send_upload_event(event_body)
            except Exception:
                pass

            results[index] = event_body

            # Log completion
            if file_exception:
                self.debug_message(f'Upload failed: {filepath} ({bytes_sent} bytes): {file_exception}')
            else:
                self.debug_message(f'Upload completed: {filepath} ({bytes_sent} bytes, {upload_time:.2f}s)')

        # Create a coroutine for every file; at most max_concurrent run at once
        self.debug_message(f'Starting upload of {len(normalized_files)} files')

        semaphore = asyncio.Semaphore(max_concurrent)

        async def upload_bounded(*args) -> None:
            async with semaphore:
                await upload_file(*args)

        upload_tasks = [
            upload_bounded(index, filepath, objinfo, mimetype)
            for index, (filepath, objinfo, mimetype) in enumerate(normalized_files)
        ]

        # Wait for all uploads to complete
        await asyncio.gather(*upload_tasks, return_exceptions=True)

        # Log summary
        successful_uploads = sum(1 for r in results if r and r.get('action') == 'complete')
        failed_uploads = len(results) - successful_uploads
        total_bytes = sum(r.get('bytes_sent', 0) for r in results if r and r.get('action') == 'complete')

        self.debug_message(
            f'Upload completed: {successful_uploads} successful, {failed_uploads} failed, {total_bytes} total bytes transferred'
        )

        return results
