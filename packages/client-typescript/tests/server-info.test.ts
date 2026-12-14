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
 * `getServerInfo`'s `version`, which the server sends as an object.
 *
 * `ServerInfoResult.version` is a string in every released floor (v1.3, v1.5,
 * v1.6, v2.0), and the engine's probe puts `rocketlib.getVersion()` there —
 * `{ version, hash, stamp }`. So the value was wrong, not the type: the string
 * comes out of the object and the object is kept whole under `build`.
 *
 * Nothing here needs a server. The probe is driven through the client's own
 * attach/request path with those stubbed, which is also the first test this
 * method has had.
 */

import { afterEach, describe, it as test, jest } from '@jest/globals';
import assert from 'node:assert/strict';
import { RocketRideClient } from '../src/client/client';

/** Answer the probe with `body`, and record nothing else. */
function probeAnswering(body: unknown): void {
	jest.spyOn(RocketRideClient.prototype, 'attach').mockImplementation(async () => undefined as never);
	jest.spyOn(RocketRideClient.prototype, 'disconnect').mockImplementation(async () => undefined as never);
	jest.spyOn(RocketRideClient.prototype, 'buildRequest').mockImplementation(
		(command: string) => ({ seq: 1, type: 'request', command }) as never,
	);
	jest.spyOn(RocketRideClient.prototype, 'request').mockImplementation(async () => ({ success: true, body }) as never);
}

describe('getServerInfo and the engine build', () => {
	afterEach(() => {
		jest.restoreAllMocks();
	});

	test('the engine sends an object: version is its string and the object is kept under build', async () => {
		probeAnswering({
			version: { version: '4.0.1', hash: 'abc123', stamp: '2026-12-08T12:00:00Z' },
			capabilities: ['saas'],
		});

		const info = await RocketRideClient.getServerInfo('http://127.0.0.1:9');

		// The string every released floor declares
		assert.equal(info.version, '4.0.1');
		assert.equal(typeof info.version, 'string');
		// And the rest of the build, for callers who want it
		assert.deepEqual(info.build, { version: '4.0.1', hash: 'abc123', stamp: '2026-12-08T12:00:00Z' });
	});

	test('an older server sends a plain string: it is left alone and there is no build', async () => {
		probeAnswering({ version: '3.9.0', capabilities: ['oss'] });

		const info = await RocketRideClient.getServerInfo('http://127.0.0.1:9');

		assert.equal(info.version, '3.9.0');
		assert.equal(info.build, undefined);
	});

	test('a probe with no version is not given one', async () => {
		// Absence stays absence: reporting '' would read as "the server answered, with nothing",
		// which is a different thing from "the server did not say".
		probeAnswering({ capabilities: ['oss'] });

		const info = await RocketRideClient.getServerInfo('http://127.0.0.1:9');

		assert.equal('version' in info, false);
		assert.equal(info.build, undefined);
	});

	test('an object with no version member leaves no version behind, but keeps the build', async () => {
		// The object is still worth handing over -- the hash and the stamp identify the build --
		// but there is no string to report, and '' would be an invention.
		probeAnswering({ version: { hash: 'abc123', stamp: '2026-12-08T12:00:00Z' }, capabilities: ['oss'] });

		const info = await RocketRideClient.getServerInfo('http://127.0.0.1:9');

		assert.equal('version' in info, false);
		assert.deepEqual(info.build, { hash: 'abc123', stamp: '2026-12-08T12:00:00Z' });
	});

	test('the endpoints are still resolved against the probed address', async () => {
		// The control: the version work goes in front of the endpoint resolution, so this is the
		// case that would fail if it had displaced it.
		probeAnswering({ version: { version: '4.0.1', hash: 'h', stamp: 's' }, capabilities: ['oss'] });

		const info = await RocketRideClient.getServerInfo('http://127.0.0.1:9');

		assert.equal(typeof info.endpoints.api, 'string');
		assert.equal(typeof info.endpoints.ui, 'string');
		assert.ok(info.endpoints.ui.includes('127.0.0.1:9'), `ui was ${info.endpoints.ui}`);
	});
});
