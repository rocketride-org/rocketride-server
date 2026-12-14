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
 * Tests only: say, with the time, when a test's WebSocket ends for a reason other than its own close.
 *
 * Three moments are written to the test output, each as one line headed [transport]:
 * - the client gave the server up: no pong within its ping timeout (with the gap in milliseconds);
 * - the socket reported an error;
 * - the socket closed with a code other than a normal close (1000) or a going-away (1001).
 * Only fixed words, the gap, the close code and the time are written: never an error's or a close's own text,
 * which could name an address. The test server's log lines carry their times too (scripts/lib/server.js), so a
 * drop can be set against what the server was doing then. Nothing else of the client changes: the methods run as
 * before.
 */

/* global require, process */
// eslint-disable-next-line @typescript-eslint/no-require-imports
const { TransportWebSocket } = require('../src/client/core/TransportWebSocket');

const say = (text) => process.stdout.write(`[transport] ${new Date().toISOString()} ${text}\n`);

const debugMessage = TransportWebSocket.prototype._debugMessage;
TransportWebSocket.prototype._debugMessage = function (message) {
	const text = String(message);
	const gap = /^No pong received for (\d+)ms/.exec(text);
	if (gap) say(`no pong for ${gap[1]} ms: the client ends the connection`);
	else if (text.startsWith('WebSocket error')) say('socket error');
	else if (text.startsWith('Error sending ping')) say('ping could not be sent');
	return debugMessage.call(this, message);
};

const handleClose = TransportWebSocket.prototype._handleClose;
TransportWebSocket.prototype._handleClose = function (epoch, socket, code, reason) {
	if (code !== 1000 && code !== 1001) say(`closed with code ${Number(code)}`);
	return handleClose.call(this, epoch, socket, code, reason);
};
