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
 * `use()` and `submit()` name the app a spec is run for (`appId`) — no server required.
 *
 * The option rides the request as `appId` on `execute` and on `rrext_submit`,
 * and is absent from the request when the caller passes none, so a call that
 * names no app sends exactly what it sent before. The id is attribution only:
 * the client does not check it, the server's refusal of a malformed one keeps
 * its code, and the stamp the server answers with (`appId`) reaches the caller.
 *
 * `sentFrom` (the app whose code sent a run) rides `execute`, `rrext_submit`
 * and `restart` the same way, apart from `appId`.
 *
 * The last block covers how both calls read the pipeline they are given: a
 * wrapped object is unwrapped, and a missing file gets the Python message.
 */

import { RocketRideClient } from '../src/client/client';
import { CommandException, PipeException } from '../src/client/exceptions';
import { describe, it, expect } from '@jest/globals';

const CONTROL_ID = '=control/00000000000000000000000000000000';
const PIPELINE = { schema: 2, project_id: 'docBrain', source: 'webhook_1', components: [] };
const APP = 'store.viewer';

/** A recorded request: the command and the arguments it carried. */
interface Sent {
	command: string;
	arguments: Record<string, unknown>;
}

/**
 * A client over a recorded request path.
 *
 * @param reply - What the server answers every command with: a body, or a refusal.
 * @returns The client and the list its requests are recorded in.
 */
function recordingClient(reply?: Record<string, unknown>): { client: RocketRideClient; sent: Sent[] } {
	// The environment is passed explicitly so the test never reads process.env
	const client = new RocketRideClient({ env: {} });

	// Each request is recorded instead of sent, and answered as the server would
	const sent: Sent[] = [];
	(client as unknown as Record<string, unknown>).request = async (message: Record<string, unknown>) => {
		const args = (message.arguments ?? {}) as Record<string, unknown>;
		sent.push({ command: String(message.command), arguments: args });
		if (reply) return reply;
		const body: Record<string, unknown> = { token: CONTROL_ID, address: 'store.docBrain.webhook_1', resolved: '@me', converged: 'started', ignored: [] };
		if (args.appId !== undefined && args.pipeline !== undefined) body.appId = args.appId;
		return { success: true, body };
	};
	return { client, sent };
}

describe('use() names the app a spec is run for', () => {
	it('sends appId on execute and answers with the stamp', async () => {
		const { client, sent } = recordingClient();

		const result = await client.use({ pipeline: PIPELINE, appId: APP });

		expect(sent[0].command).toBe('execute');
		expect(sent[0].arguments.appId).toBe(APP);
		expect(result.appId).toBe(APP);
		expect(result.address).toBe('store.docBrain.webhook_1');
	});

	it('sends no appId when none is passed', async () => {
		const { client, sent } = recordingClient();

		const result = await client.use({ pipeline: PIPELINE, useExisting: true });

		expect(sent[0].arguments).not.toHaveProperty('appId');
		expect(result).not.toHaveProperty('appId');
	});

	it('keeps the code of a malformed app id', async () => {
		const { client, sent } = recordingClient({ success: false, message: "appId 'viewer' is not an app id: expected developerId.appSlug", code: 'TASK_INVALID_ARGUMENT' });

		const refused = await client.use({ pipeline: PIPELINE, appId: 'viewer' }).catch((err: unknown) => err);

		// The client sends the id as given: the grammar is the server's to check
		expect(sent[0].arguments.appId).toBe('viewer');
		expect(refused).toBeInstanceOf(CommandException);
		expect((refused as CommandException).code).toBe('TASK_INVALID_ARGUMENT');
	});
});

describe('submit() names the app a spec is run for', () => {
	it('sends appId on rrext_submit for a spec call', async () => {
		const { client, sent } = recordingClient();

		const result = await client.submit({ pipeline: PIPELINE, data: 'x', appId: APP });

		expect(sent[0].command).toBe('rrext_submit');
		expect(sent[0].arguments.appId).toBe(APP);
		expect(result.appId).toBe(APP);
	});

	it('sends no appId when none is passed', async () => {
		const { client, sent } = recordingClient();

		await client.submit({ pipeline: PIPELINE, data: 'x' });

		expect(sent[0].arguments).not.toHaveProperty('appId');
	});

	it('sends an explicit appId on a name call as given, for the server to list in ignored', async () => {
		const { client, sent } = recordingClient({ success: true, body: { token: CONTROL_ID, address: 'acme.docBrain.webhook_1', resolved: '@team', converged: 'none', ignored: ['appId'] } });

		const result = await client.submit({ name: 'acme.docBrain', data: 'x', appId: APP });

		expect(sent[0].arguments.appId).toBe(APP);
		expect(result.ignored).toEqual(['appId']);
		expect(result).not.toHaveProperty('appId');
	});

	it('keeps the code of a malformed app id', async () => {
		const { client } = recordingClient({ success: false, message: "appId 'viewer' is not an app id: expected developerId.appSlug", code: 'TASK_INVALID_ARGUMENT' });

		const refused = await client.submit({ pipeline: PIPELINE, data: 'x', appId: 'viewer' }).catch((err: unknown) => err);

		expect(refused).toBeInstanceOf(PipeException);
		expect((refused as PipeException).code).toBe('TASK_INVALID_ARGUMENT');
	});
});

describe('use(), submit() and restart() say which app sent the run', () => {
	it('sends sentFrom beside the call, apart from appId', async () => {
		const { client, sent } = recordingClient();

		await client.use({ pipeline: PIPELINE, sentFrom: APP });
		await client.submit({ pipeline: PIPELINE, data: 'x', appId: 'store.other', sentFrom: APP });
		await client.submit({ app: { appId: APP, pipe: 'p.pipe', version: 3 }, data: 'x', sentFrom: APP });
		await client.restart({ token: CONTROL_ID, projectId: 'docBrain', source: 'webhook_1', pipeline: PIPELINE, sentFrom: APP });

		expect(sent.map((request) => [request.command, request.arguments.sentFrom])).toEqual([
			['execute', APP],
			['rrext_submit', APP],
			['rrext_submit', APP],
			['restart', APP],
		]);
		expect(sent[1].arguments.appId).toBe('store.other');
	});

	it('sends no sentFrom when none is passed', async () => {
		const { client, sent } = recordingClient();

		await client.use({ pipeline: PIPELINE });
		await client.submit({ pipeline: PIPELINE, data: 'x' });
		await client.restart({ token: CONTROL_ID, projectId: 'docBrain', source: 'webhook_1', pipeline: PIPELINE });

		for (const request of sent) expect(request.arguments).not.toHaveProperty('sentFrom');
	});
});

describe.each([
	['use', (c: RocketRideClient, input: object) => c.use(input)],
	['submit', (c: RocketRideClient, input: object) => c.submit({ ...input, data: 'x' })],
])('%s() reads a pipeline as the Python client does', (_name, call) => {
	it('unwraps a { pipeline: { ... } } object', async () => {
		const { client, sent } = recordingClient();

		await call(client, { pipeline: { pipeline: PIPELINE } });

		expect(sent[0].arguments.pipeline).toEqual(PIPELINE);
	});

	it("keeps Node's not-found error for a missing file and gives it the Python message", async () => {
		const { client, sent } = recordingClient();
		const enoent = Object.assign(new Error("ENOENT: no such file or directory, open 'nope.pipe'"), { code: 'ENOENT', path: 'nope.pipe' });
		(client as unknown as Record<string, unknown>)._loadNodeFsPromises = async () => ({ readFile: async () => Promise.reject(enoent) });

		const err = await call(client, { filepath: 'nope.pipe' }).catch((e: unknown) => e);

		expect(err).toBe(enoent);
		expect(enoent).toMatchObject({ code: 'ENOENT', path: 'nope.pipe', message: "Pipeline file not found: 'nope.pipe'. Please provide a valid file path or use inline pipeline configuration." });
		expect(sent).toEqual([]);
	});

	// The numbers in a pipeline file follow the policy every other .pipe reader applies (the
	// Python client's _json_numbers, this client's refuseUnsafeIntegers): a literal JSON.parse
	// cannot hold as written is refused, naming the file, before anything is sent.
	it.each([
		['1e400', 'outside the range'],
		['1e-400', 'underflows to zero'],
	])('refuses a pipeline file holding %s before any request', async (literal, words) => {
		const { client, sent } = recordingClient();
		const text = `{"schema": 2, "components": [{"id": "a", "config": {"n": ${literal}}}]}`;
		(client as unknown as Record<string, unknown>)._loadNodeFsPromises = async () => ({ readFile: async () => Buffer.from(text, 'utf-8') });

		const err = await call(client, { filepath: 'odd.pipe' }).catch((e: unknown) => e);

		expect(err).toBeInstanceOf(Error);
		expect((err as Error).message).toContain("Invalid pipeline file 'odd.pipe'");
		expect((err as Error).message).toContain(literal);
		expect((err as Error).message).toContain(words);
		expect(sent).toEqual([]);
	});

	it('reads an ordinary pipeline file and sends it unwrapped', async () => {
		const { client, sent } = recordingClient();
		const text = JSON.stringify({ pipeline: { ...PIPELINE, components: [{ id: 'a', config: { ratio: 0.5, zero: 0 } }] } });
		(client as unknown as Record<string, unknown>)._loadNodeFsPromises = async () => ({ readFile: async () => Buffer.from(text, 'utf-8') });

		await call(client, { filepath: 'ok.pipe' });

		expect(sent[0].arguments.pipeline).toEqual({ ...PIPELINE, components: [{ id: 'a', config: { ratio: 0.5, zero: 0 } }] });
	});

	it('refuses a pipeline file containing invalid UTF-8 bytes before any request', async () => {
		const { client, sent } = recordingClient();
		const badBytes = Buffer.concat([Buffer.from('{"schema":2,"name":"caf', 'ascii'), Buffer.from([0xe9]), Buffer.from('"}', 'ascii')]);
		(client as unknown as Record<string, unknown>)._loadNodeFsPromises = async () => ({ readFile: async () => badBytes });

		await expect(call(client, { filepath: 'cp1252.pipe' })).rejects.toThrow(/utf-8/i);
		expect(sent).toEqual([]);
	});
});
