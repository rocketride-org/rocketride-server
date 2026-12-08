// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

/**
 * The credential the host answers is the one its live connection presented,
 * held with the attempt that presented it (R495): answered only while that
 * attempt's connection is up, replaced by the next attempt, none otherwise.
 * The host-level sequences (a switch in flight, the reconnect, no
 * connection) are in previewSessions.test.ts.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { PresentedCredential } from '../connection/presentedCredential';

test("the live attempt's credential is answered while its connection is up", () => {
	const held = new PresentedCredential();
	held.present(1, 'alice-token');
	assert.equal(held.of({ attempt: 1, connected: true }), 'alice-token');
});

test('presented but not connected (a connect that failed, a dropped socket) answers none', () => {
	const held = new PresentedCredential();
	held.present(1, 'alice-token');
	assert.equal(held.of({ attempt: 1, connected: false }), '');
	// The SDK's own reconnect keeps the attempt: the same credential is answered again
	assert.equal(held.of({ attempt: 1, connected: true }), 'alice-token');
});

test("a credential is never answered for another attempt's connection", () => {
	const held = new PresentedCredential();
	held.present(1, 'alice-token');
	// A newer attempt owns the connection but has not presented yet
	assert.equal(held.of({ attempt: 2, connected: true }), '');
	held.present(2, 'bob-token');
	assert.equal(held.of({ attempt: 2, connected: true }), 'bob-token');
	assert.equal(held.of({ attempt: 1, connected: true }), '');
});

test('no attempt, or a cleared hold, answers none', () => {
	const held = new PresentedCredential();
	assert.equal(held.of({ attempt: undefined, connected: true }), '');
	held.present(1, 'alice-token');
	assert.equal(held.of({ attempt: undefined, connected: true }), '');
	held.clear();
	assert.equal(held.of({ attempt: 1, connected: true }), '');
});
