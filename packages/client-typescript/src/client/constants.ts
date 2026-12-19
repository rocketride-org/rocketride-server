/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * SDK version — automatically synced from package.json during build.
 */
export const SDK_VERSION = '2.0.0';

/**
 * Default protocol for connections when none is specified.
 */
export const CONST_DEFAULT_WEB_PROTOCOL = 'http://';

/**
 * Default hostname for local RocketRide instances.
 */
export const CONST_DEFAULT_WEB_HOST = 'localhost';

/**
 * Default server port for self-hosted / local RocketRide instances.
 * Applied when no port is specified in the URI.
 */
export const CONST_DEFAULT_WEB_PORT = '5565';

/**
 * Default local RocketRide service endpoint URL.
 */
export const CONST_DEFAULT_WEB_LOCAL = `${CONST_DEFAULT_WEB_PROTOCOL}${CONST_DEFAULT_WEB_HOST}:${CONST_DEFAULT_WEB_PORT}`;

/**
 * Default cloud RocketRide service endpoint URL.
 * Used when no custom URI is provided in the client configuration.
 */
export const CONST_DEFAULT_WEB_CLOUD = 'https://api.rocketride.ai';

/**
 * @deprecated Use CONST_DEFAULT_WEB_CLOUD instead.
 */
export const CONST_DEFAULT_SERVICE = CONST_DEFAULT_WEB_CLOUD;

/**
 * WebSocket connection timeout in seconds.
 * If no communication occurs within this period, the connection may be considered stale.
 */
export const CONST_SOCKET_TIMEOUT = 180;

/**
 * submit() data up to this many bytes travels inline in ONE request; larger
 * payloads stream through pipe open/write/close. send() and chat() send a payload of that size in ONE request too.
 * One shared constant with the server and the Python SDK (1 MiB).
 */
export const SUBMIT_INLINE_MAX = 1024 * 1024;

/**
 * What a server names in its login answer's `serverFeatures` when it runs a
 * whole small request in one `process` frame: it numbers its request trees and
 * sends a tree's SSE events to the connection that opened it, stamped with the
 * request's own number. A server that does not name it gets a pipe (open,
 * write, close) and the pipe's own SSE subscription.
 * One shared constant with the server and the Python SDK.
 */
export const FEATURE_ONE_FRAME = 'process';

/**
 * What a server names in `serverFeatures` when a pipe's data may be sent as
 * `rrext_write_stream` events (no response) with an acknowledged `write` every
 * STREAM_WINDOW events. Each frame names its place in the pipe's stream
 * (`streamSeq`, from 0); the task puts them in order, and an acknowledged write
 * is answered once every frame before it has reached the pipeline, with the
 * first error any of them hit. The last frame of one streamed write is a
 * `write` that says so (`streamEnd`).
 * One shared constant with the server and the Python SDK.
 */
export const FEATURE_STREAM = 'stream';

/** The event a stream frame travels as. Its fields, the data among them, are in the event's body. */
export const STREAM_EVENT = 'rrext_write_stream';

/** Bytes per stream frame (255 KB). One shared constant with the Python SDK. */
export const STREAM_CHUNK = 255 * 1024;

/** Bytes per file-upload write chunk in `sendFiles()` (1 MiB, matching Python `send_files()`). */
export const UPLOAD_CHUNK_SIZE = 1024 * 1024;

/** Events sent between two acknowledged writes: with the frame size, about 8 MB in flight per pipe. */
export const STREAM_WINDOW = 32;

/** Acknowledged writes that may be unanswered before the sender waits for the oldest. */
export const STREAM_ACKS_OUTSTANDING = 2;

/**
 * The wire protocol major this SDK speaks. It is sent as `protocol` in the login
 * arguments; the server refuses a login whose protocol it does not speak.
 * One shared constant with the server and the Python SDK.
 */
export const WIRE_PROTOCOL = 2;

/**
 * WebSocket ping interval in seconds.
 * Ping frames are sent at this interval to detect dead connections.
 */
export const CONST_WS_PING_INTERVAL = 15;

/**
 * WebSocket ping timeout in seconds.
 * If no pong response is received within this period after a ping,
 * the connection is considered dead and will be closed.
 */
export const CONST_WS_PING_TIMEOUT = 60;

/**
 * The mask stored environment variables were listed with. Stored variables
 * have been removed (`account.getEnv` and `account.setEnv` reject), so
 * nothing answers with it; it stays exported because the public surface is
 * frozen.
 *
 * @deprecated Stored environment variables have been removed: nothing reads them. A node takes a secret from its connection (Settings > Agent Connections).
 */
export const CONST_ENV_MASK = '••••••••';

/**
 * Default store directory for project pipeline files.
 * Use this constant instead of hardcoding '.projects'.
 */
export const PROJECT_DIR = '.projects';
