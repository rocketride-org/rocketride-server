# =============================================================================
# RocketRide Engine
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

"""The places tool_tenki reaches into Luxor SDK internals, kept engine-free so test_tool_tenki_sdk.py runs them."""

from __future__ import annotations

import functools
import threading
import time
from contextlib import contextmanager
from typing import TYPE_CHECKING, Callable, Iterator

if TYPE_CHECKING:
    from tenki_sandbox._transport import GrpcSandboxRPC

# The file calls that return one answer. The streaming read and write are left alone: the node uses neither.
UNARY_FILE_CALLS = frozenset({'stat', 'read_file', 'write_file', 'list', 'mkdir', 'remove'})

#: The least time a file call is sent with inside a ``calls_until`` block; with less left it is not sent at all.
MIN_CALL_SECS = 2.0

#: The channel option that stops gRPC picking a proxy from the environment (grpc_proxy, https_proxy, http_proxy, and
#: no_grpc_proxy or no_proxy for the exceptions).
NO_ENVIRONMENT_PROXY = ('grpc.enable_http_proxy', 0)


class DiscardStream:
    """Takes the place of a ``ProcessStream``: accepts every chunk and keeps none."""

    def push(self, data: bytes) -> None:
        pass

    def close(self) -> None:
        pass

    def fail(self, error: Exception) -> None:
        pass

    def __iter__(self):
        return iter(())

    def read(self) -> bytes:
        return b''

    def read_text(self, encoding: str = 'utf-8') -> str:
        return ''


def control_plane_rpc(*, auth_token: str, base_url: str, timeout: float) -> GrpcSandboxRPC:
    """The connection ``Client(rpc=...)`` sends control-plane calls through: the SDK's own, minus the environment proxy.

    Given ``rpc``, ``Client`` builds no connection of its own and sends every
    control-plane call, the API key with each, through this one (luxor-ai 1.5.2).

    Args:
        auth_token: The Luxor Sandbox connection's API key; the SDK refuses one without lx_ or tk_ here, as
            ``Client`` would.
        base_url: The connection's effective API URL.
        timeout: The deadline of every unary control-plane call, in seconds.
    """
    # Step 1: imported here rather than at module scope, so the node's tests that fake the SDK can still load this
    # module; GrpcSandboxRPC is the class Client itself builds the connection with
    from tenki_sandbox._transport import CHANNEL_OPTIONS, GrpcConfig, GrpcSandboxRPC, auth_metadata

    # The key is checked by the SDK's own rule before anything is opened: a refused key opens no channel
    auth_metadata(auth_token)

    # Step 2: the SDK's own options (keepalive, user agent, reply size) kept, with the environment's proxy turned
    # off: gRPC otherwise sends this channel, and the key it carries, through whatever proxy the engine host's
    # environment names. The data-plane channel is not covered: the SDK builds it from its CHANNEL_OPTIONS
    # constant (tenki_sandbox/data_plane.py), which the node cannot reach, so it still follows such a proxy.
    options = tuple(option for option in CHANNEL_OPTIONS if option[0] != NO_ENVIRONMENT_PROXY[0])
    config = GrpcConfig(
        base_url=base_url,
        auth_token=auth_token,
        timeout=timeout,
        channel_options=options + (NO_ENVIRONMENT_PROXY,),
    )
    return GrpcSandboxRPC(config)


def stop_keeping_output(process) -> None:
    """Make the SDK drop everything ``process`` prints from now on, and end the streams its readers block on."""
    # The SDK keeps every chunk until the command exits, with no limit, but looks the streams up on the process for
    # each frame (Process._pump, luxor-ai 1.5.2), so swapping them is what stops the keeping.
    replaced = (process.stdout, process.stderr)
    process.stdout, process.stderr = DiscardStream(), DiscardStream()
    for stream in replaced:
        stream.close()


class FileCallDeadline:
    """Stands in for the object a session's file API sends its calls through, adding a gRPC deadline.

    Every unary call gets the session's deadline. Inside a ``calls_until``
    block a call made on that thread gets less, so it ends by the block's
    end, and one made with too little time left is not sent: the block's
    ``refuse`` builds the error raised instead. Other threads' calls on the
    same session keep the session's deadline.
    """

    def __init__(self, rpc, timeout: float) -> None:
        """Wrap ``rpc``, sending each unary call with ``timeout`` seconds unless a block on its thread says less."""
        # Step 1: the SDK's own call object and the session's deadline
        self._rpc = rpc
        self._timeout = timeout
        # Step 2: per thread, (start, seconds, refuse) of the ``calls_until`` block the thread is in, if any
        self._block = threading.local()

    def __getattr__(self, name: str):
        """The SDK's call ``name``, given its deadline when it is a unary file call."""
        # Step 1: the deadline is worked out as the call is made, so it counts the time left at that moment
        call = getattr(self._rpc, name)
        return functools.partial(call, timeout=self._deadline(name)) if name in UNARY_FILE_CALLS else call

    def _deadline(self, name: str) -> float:
        """The seconds a call made now is sent with; raises the block's error when too little is left to send it."""
        # Step 1: outside a block every call gets the session's deadline
        block = getattr(self._block, 'value', None)
        if block is None:
            return self._timeout

        # Step 2: inside one the call must end by the block's end, and is not sent when it could only time out;
        # counted as seconds minus the time passed, so a clock that has not moved gives exactly ``seconds``
        start, seconds, refuse = block
        left = seconds - (time.monotonic() - start)
        if left < MIN_CALL_SECS:
            raise refuse(name)
        return min(self._timeout, left)

    @contextmanager
    def ending_by(self, start: float, seconds: float, refuse: Callable[[str], Exception]) -> Iterator[None]:
        """Make this thread's calls in the block end ``seconds`` after ``start`` (a ``time.monotonic()`` value)."""
        # Step 1: the block's bound, restoring an enclosing block's when it ends
        prior = getattr(self._block, 'value', None)
        self._block.value = (start, seconds, refuse)
        try:
            yield
        finally:
            self._block.value = prior


def bound_file_calls(session, timeout: float) -> None:
    """Send every unary file call of ``session`` with a deadline; raises AttributeError if the SDK changed shape."""
    # The SDK sends file calls with no deadline (tenki 1.0.6 to luxor-ai 1.5.2) and its file API takes none, so one
    # stalled connection would hang them for good; SandboxFS._rpc is the one object they all go out through.
    files = session.fs
    files._rpc = FileCallDeadline(files._rpc, timeout)


@contextmanager
def calls_until(session, start: float, seconds: float, refuse: Callable[[str], Exception]) -> Iterator[None]:
    """Make the unary file calls of ``session`` this thread makes in the block end ``seconds`` after ``start``.

    Args:
        session: A session whose file calls ``bound_file_calls`` bounded, as every session the node uses is.
        start: The ``time.monotonic()`` value the block's time counts from.
        seconds: How long after ``start`` each call must end by.
        refuse: Builds the error for a call not sent because too little time is left, from the call's name.
    """
    # Step 1: the session's deadline wrapper carries the block; it is there on every session the node uses
    with session.fs._rpc.ending_by(start, seconds, refuse):
        yield


def run_ended(process) -> bool:
    """Whether ``process``'s exit or run error is in: the SDK records either before it ends the streams."""
    # Not _done alone: luxor-ai 1.5.2 sets it only after ending the streams, which a reader sees first.
    if getattr(process, '_result', None) is not None or getattr(process, '_error', None) is not None:
        return True
    done = getattr(process, '_done', None)
    return done is not None and done.is_set()


def reset_data_plane(session) -> None:
    """Drop ``session``'s data-plane connection so its next use connects afresh, as a resume that returns does."""
    # Sandbox._resume (luxor-ai 1.5.2) raises ResumeWaitTimeoutError before its own reset, though the resume may still
    # land, possibly on another host; wait_ready keeps the old connection if the endpoint reads the same.
    session._reset_data_plane()
