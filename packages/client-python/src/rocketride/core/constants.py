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
Core Constants for RocketRide Client.

This module defines global constants used throughout the RocketRide client library.
These constants provide default values, timeouts, and service endpoints that
ensure consistent behavior across all client operations.

Constants:
    CONST_DEFAULT_SERVICE: Default RocketRide service URI. This is used when no
                          custom service URI is provided during client initialization.
                          Points to the official RocketRide Enterprise as a Service (EaaS)
                          endpoint.

    CONST_SOCKET_TIMEOUT: WebSocket timeout in seconds. This value controls how long
                         the client will wait for server responses before timing out.
                         Set to 180 seconds (3 minutes) to accommodate long-running
                         operations while still detecting dead connections.

Usage:
    from rocketride.core.constants import CONST_DEFAULT_SERVICE, CONST_SOCKET_TIMEOUT

    # Use default service endpoint
    client = RocketRideClient(uri=CONST_DEFAULT_SERVICE, auth='api_key')

    # Access timeout for custom configurations
    custom_timeout = CONST_SOCKET_TIMEOUT * 2  # Double the default timeout
"""

# Default protocol for connections when none is specified
CONST_DEFAULT_WEB_PROTOCOL = 'http://'

# Default hostname for local RocketRide instances
CONST_DEFAULT_WEB_HOST = 'localhost'

# Default server port for self-hosted / local RocketRide instances.
# Applied when no port is specified in the URI.
CONST_DEFAULT_WEB_PORT = 5565

# Default local RocketRide service endpoint URL
CONST_DEFAULT_WEB_LOCAL = f'{CONST_DEFAULT_WEB_PROTOCOL}{CONST_DEFAULT_WEB_HOST}:{CONST_DEFAULT_WEB_PORT}'

# Default cloud RocketRide service endpoint URL
# This points to the production Enterprise as a Service (EaaS) instance
CONST_DEFAULT_WEB_CLOUD = 'https://api.rocketride.ai'

# Deprecated: use CONST_DEFAULT_WEB_CLOUD instead
CONST_DEFAULT_SERVICE = CONST_DEFAULT_WEB_CLOUD

# WebSocket timeout in seconds
# This controls how long to wait for server responses before timing out
# Set to 3 minutes to handle long-running operations like large file uploads
# or complex pipeline processing while still detecting connection failures
CONST_SOCKET_TIMEOUT = 180

# WebSocket ping interval in seconds
# Ping frames are sent at this interval to detect dead connections
CONST_WS_PING_INTERVAL = 15

# WebSocket ping timeout in seconds
# If no pong response is received within this period after a ping,
# the connection is considered dead and will be closed
CONST_WS_PING_TIMEOUT = 300

# WebSocket close handshake timeout in seconds (matches the TS SDK's 500 ms
# close fallback so disconnect()/detach() against a hung peer returns promptly
# after deauth rather than blocking up to CONST_SOCKET_TIMEOUT).
CONST_WS_CLOSE_TIMEOUT = 0.5

# The largest WebSocket message the server takes and may send, in bytes: its
# CONST_WEB_WS_MAX_SIZE (250 MiB). The server closes the connection (code 1009) on
# a larger one. One value with the server and the TypeScript SDK
CONST_WS_MAX_SIZE = 250 * 1024 * 1024

# The mask stored environment variables were listed with. Stored variables
# have been removed (account.get_env and set_env raise), so nothing answers
# with it; it stays exported because the public surface is frozen.
CONST_ENV_MASK = '••••••••'

# submit() data up to this many bytes travels inline in ONE request; larger
# payloads stream through pipe open/write/close. send() and chat() send a payload of that size in ONE request too.
# One shared constant with the server and the TypeScript SDK (1 MiB).
SUBMIT_INLINE_MAX = 1024 * 1024

# What a server names in its login answer's `serverFeatures` when it runs a whole
# small request in one `process` frame: it numbers its request trees and sends
# a tree's SSE events to the connection that opened it, stamped with the
# request's own number. A server that does not name it gets a pipe (open,
# write, close) and the pipe's own SSE subscription.
# One shared constant with the server and the TypeScript SDK.
FEATURE_ONE_FRAME = 'process'

# Streamed writes.
# What a server names in `serverFeatures` when a pipe's data may be sent as `rrext_write_stream`
# events (no response) with an acknowledged `write` every STREAM_WINDOW events. Each frame names
# its place in the pipe's stream (`streamSeq`, from 0); the task puts them in order, and an
# acknowledged write is answered once every frame before it has reached the pipeline, with the
# first error any of them hit. The last frame of one streamed write is a `write` that says so
# (`streamEnd`).
FEATURE_STREAM = 'stream'
# The event a stream frame travels as. Its fields, the data among them, are in the event's body
STREAM_EVENT = 'rrext_write_stream'
# Bytes per stream frame. 255 KB: measured 2026-12-14, an upload at this size ran 1.6 to 1.8
# times faster than at 1 MB (12.8 MB and 802 MB files); 192 KB to 512 KB were close to it,
# 128 KB and under and 768 KB and over were slower
STREAM_CHUNK = 255 * 1024
# Events sent between two acknowledged writes: with the frame size, about 8 MB in flight per
# pipe. Measured through the latency proxy with 1 MB frames: a window of 4 MB cost a 12.8 MB
# upload one more round trip than 8, 16 or 32 MB, which did not differ
STREAM_WINDOW = 32
# Acknowledged writes that may be unanswered before the sender waits for the oldest
STREAM_ACKS_OUTSTANDING = 2

# How long, in ms, a cancelled call waits for the server's answer to its cancel when the client has
# no request_timeout (one set bounds it instead); after it the call ends TASK_CANCELLED, saying the
# server did not confirm the cancel. Read at each cancel. The TypeScript SDK's has the same name and value
CANCEL_ANSWER_MS = 30_000

# The wire protocol major this SDK speaks. It is sent as `protocol` in the login
# arguments; the server refuses a login whose protocol it does not speak.
# One shared constant with the server and the TypeScript SDK.
WIRE_PROTOCOL = 2

# Default store directory for project pipeline files.
# Use this constant instead of hardcoding '.projects'.
PROJECT_DIR = '.projects'
