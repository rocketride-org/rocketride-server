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
 * Looking a run up throws when it is not there, and does not answer with nothing.
 *
 * Both methods promised `undefined` for a task that is not found, and neither
 * could deliver it: `call()` throws on a failed response, and the server throws
 * for a missing run and for a refused one through the same path. So the contract
 * was corrected to say what happens, and these cases keep it true.
 */

import { afterEach, describe, it as test, jest } from '@jest/globals';
import assert from 'node:assert/strict';
import { RocketRideClient } from '../src/client/client';

/** A client whose every command fails the way the server fails a missing run. */
function refusing(message: string): RocketRideClient {
	jest.spyOn(RocketRideClient.prototype, 'call').mockImplementation(async () => {
		throw new Error(message);
	});
	return new RocketRideClient({ uri: 'http://127.0.0.1:9', persist: false });
}

/** A client whose every command answers with `body`. */
function answering(body: unknown): RocketRideClient {
	jest.spyOn(RocketRideClient.prototype, 'call').mockImplementation(async () => body as never);
	return new RocketRideClient({ uri: 'http://127.0.0.1:9', persist: false });
}

describe('looking up a run', () => {
	afterEach(() => {
		jest.restoreAllMocks();
	});

	test('a run that is not there throws rather than returning undefined', async () => {
		const client = refusing('task not found');

		await assert.rejects(client.getTaskToken({ projectId: 'proj-123', source: 'webhook_1' }), /task not found/);
	});

	test('the pipeline lookup throws as well', async () => {
		const client = refusing('task not found');

		await assert.rejects(client.getTaskPipeline('=control/0123456789abcdef'), /task not found/);
	});

	test('a control with no pipeline is the undefined the type keeps', async () => {
		// The case the optional exists for: a control's pipeline is optional server-side and the
		// handler passes it through, so a successful answer can carry null. That is a control's
		// state, and it is the only thing undefined means here.
		const client = answering({ pipeline: null });

		assert.equal(await client.getTaskPipeline('=control/0123456789abcdef'), null);
	});

	test('a successful lookup gives the control id', async () => {
		// The control: a successful answer always carries it, which is why the optional is gone.
		const client = answering({ token: '=control/0123456789abcdef', address: 'dev.proj.webhook_1' });

		assert.equal(await client.getTaskToken({ projectId: 'proj-123', source: 'webhook_1' }), '=control/0123456789abcdef');
	});
});

/** A client that records each request it puts on the wire and answers every one with `body`. */
function recording(body: unknown): { client: RocketRideClient; sent: Array<{ command?: string; arguments?: Record<string, unknown> }> } {
	const client = new RocketRideClient({ uri: 'http://127.0.0.1:9', persist: false });
	const sent: Array<{ command?: string; arguments?: Record<string, unknown> }> = [];
	jest.spyOn(client, 'request').mockImplementation(async (request) => {
		sent.push({ command: request.command, arguments: request.arguments });
		return { type: 'response', command: request.command, seq: 1, request_seq: 0, success: true, body } as never;
	});
	return { client, sent };
}

describe("a team's deployed run", () => {
	afterEach(() => {
		jest.restoreAllMocks();
	});

	test("the lookup sends the team, so it finds the team's run and not the caller's own dev run", async () => {
		const { client, sent } = recording({ token: '=control/0123456789abcdef' });

		await client.getTaskToken({ projectId: 'proj-123', source: 'scan_1', teamId: '=team/local' });

		assert.deepEqual(sent, [{ command: 'rrext_get_token', arguments: { projectId: 'proj-123', source: 'scan_1', teamId: '=team/local' } }]);
	});

	test('run-now dispatches as the team it names', async () => {
		const { client, sent } = recording({ token: '=control/0123456789abcdef', address: 'dev.proj-123.scan_1', version: 1 });

		await client.deploy.run('proj-123', 'scan_1', '=team/local');

		assert.deepEqual(sent, [{ command: 'rrext_deploy_pipe', arguments: { subcommand: 'run', projectId: 'proj-123', sourceId: 'scan_1', teamId: '=team/local' } }]);
	});
});
