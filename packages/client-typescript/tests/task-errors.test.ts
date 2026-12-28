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
 * Task failures carry a machine-readable code (#2097).
 *
 * `DAPException` exposes `code` / `hint` from the server packet, and
 * `DataPipe.open()` keeps the server's message as the message while putting the
 * developer checklist in `hint`.
 */

import { jest } from '@jest/globals';
import { DataPipe, RocketRideClient } from '../src/client/client';
import { CONNECTIONS_LANDING_SECTION, CommandException, ConnectionException, DAPException, PipeException } from '../src/client/exceptions';
import { Question } from '../src/client/schema/Question';
import { runCliCommand } from '../src/cli/common';

/** A client stub: enough surface for DataPipe.open(), no transport. */
function stubClient(response: Record<string, unknown>): RocketRideClient {
	return {
		buildRequest: (command: string, extra: Record<string, unknown>) => ({ command, ...extra }),
		request: async () => response,
		didFail: (r: Record<string, unknown>) => r.success === false,
	} as unknown as RocketRideClient;
}

/** Open a pipe against a stub that fails, and return the exception it threw. */
async function openAndCatch(response: Record<string, unknown>): Promise<PipeException> {
	const pipe = new DataPipe(stubClient(response), 'tk_gone');
	try {
		await pipe.open();
	} catch (e) {
		return e as PipeException;
	}
	throw new Error('expected open() to reject');
}

const notRunning = { success: false, message: 'Your pipeline is not running', code: 'TASK_NOT_REGISTERED' };

describe('task error codes', () => {
	it('exposes code and hint from the server packet', () => {
		const e = new PipeException({ message: 'Your pipeline is not running', code: 'TASK_NOT_REGISTERED', hint: 'Common causes:\n- ...' });

		expect(e.message).toBe('Your pipeline is not running');
		expect(e.code).toBe('TASK_NOT_REGISTERED');
		expect(e.hint).toMatch(/^Common causes:/);
	});

	it('leaves code and hint absent when the packet has neither', () => {
		const e = new DAPException({ message: 'boom' });

		expect(e.code).toBeUndefined();
		expect(e.hint).toBeUndefined();
		expect('code' in JSON.parse(JSON.stringify(e))).toBe(false);
	});

	it('ignores a non-string code', () => {
		const e = new DAPException({ message: 'boom', code: 42 });

		expect(e.code).toBeUndefined();
	});

	it('reads no names field from the packet: a names list stays in dapResult only', () => {
		const e = new CommandException({ message: 'refused', code: 'TASK_STOPPED', names: ['ROCKETRIDE_A'] });

		expect(Object.keys(e)).not.toContain('names');
		expect(e.dapResult.names).toEqual(['ROCKETRIDE_A']);
	});

	it('reads missing as an empty list, and authUrl as absent, when the packet has none', () => {
		const e = new DAPException({ message: 'boom' });

		expect(e.missing).toEqual([]);
		expect(e.authUrl).toBeUndefined();
		expect(new DAPException({ message: 'boom', missing: 'qdrant_1', authUrl: 7 }).missing).toEqual([]);
	});

	it('names the argument an invalid-argument refusal names (R307), and nothing else', () => {
		const e = new CommandException({ message: 'taken', code: 'TASK_INVALID_ARGUMENT', field: 'name' });
		expect(e.code).toBe('TASK_INVALID_ARGUMENT');
		expect(e.field).toBe('name');
		expect(new DAPException({ message: 'boom' }).field).toBeUndefined();
		expect(new DAPException({ message: 'boom', field: 7 }).field).toBeUndefined();
		expect(new DAPException({ message: 'boom', field: '' }).field).toBeUndefined();
	});

	it('names the argument that answers an invalid-argument refusal (T1), and nothing else', () => {
		const e = new CommandException({ message: 'moved', code: 'TASK_INVALID_ARGUMENT', field: 'fields.url', requires: 'secretFields' });
		expect([e.field, e.requires]).toEqual(['fields.url', 'secretFields']);
		expect(new DAPException({ message: 'boom' }).requires).toBeUndefined();
		expect(new DAPException({ message: 'boom', requires: 7 }).requires).toBeUndefined();
		expect(new DAPException({ message: 'boom', requires: '' }).requires).toBeUndefined();
		const moved = new CommandException({ message: 'moved', code: 'TASK_INVALID_ARGUMENT', field: 'fields.url', fields: ['fields.url', 'fields.caCertificate', 7, ''] });
		expect(moved.fields).toEqual(['fields.url', 'fields.caCertificate']);
		expect(new DAPException({ message: 'boom' }).fields).toBeUndefined();
		expect(new DAPException({ message: 'boom', fields: 'fields.url' }).fields).toBeUndefined();
	});

	it('keeps only the well-formed missing entries, with only their declared fields', () => {
		const e = new DAPException({
			message: 'refused',
			code: 'TASK_AUTH_REQUIRED',
			missing: [
				{ node: 'a', type: 'qdrant', label: 'Qdrant', name: 'Vectors', reason: 'name_not_found', extra: 1, text: 'no Qdrant connection called "Vectors" is available to you' },
				{ node: 'b', type: 'qdrant', label: 'Qdrant', reason: 'no_connection_name' },
				null,
				'c',
				{ node: 'd', title: 'Product docs', type: 'qdrant', label: 'Qdrant', name: 'Vectors', reason: 'not_allowed', level: 'org', scopes: [{ field: 'collection', value: 'x' }, 'x', 2], credentialId: 5, text: 'Vectors (the organization\'s) does not allow x' },
			],
		});

		// An entry without its sentence (text) is dropped; a field that is not its type is left out
		expect(e.missing).toEqual([
			{ node: 'a', type: 'qdrant', label: 'Qdrant', name: 'Vectors', reason: 'name_not_found', text: 'no Qdrant connection called "Vectors" is available to you' },
			{ node: 'd', title: 'Product docs', type: 'qdrant', label: 'Qdrant', name: 'Vectors', reason: 'not_allowed', level: 'org', scopes: [{ field: 'collection', value: 'x' }], text: 'Vectors (the organization\'s) does not allow x' },
		]);
	});

	it('keeps the credential refusal fields own fields, so they cross a bus that copies own fields', () => {
		const missing = [{ node: 'a', title: 'Product docs', type: 'qdrant', label: 'Qdrant', reason: 'no_connection_name', text: 'names no connection' }];
		const e = new CommandException({ message: 'refused', code: 'TASK_AUTH_REQUIRED', missing, authUrl: 'https://h/?settings=x' });

		expect(Object.keys(e)).toEqual(expect.arrayContaining(['missing', 'authUrl']));
		expect(JSON.parse(JSON.stringify(e))).toMatchObject({ missing, authUrl: 'https://h/?settings=x' });
	});

	it("names the Settings section an authUrl opens exactly as the server writes it (packages/ai's CONNECTIONS_LANDING_SECTION)", () => {
		expect(CONNECTIONS_LANDING_SECTION).toBe('agent-connections:agents');
	});

	it('open() keeps the server message and moves the checklist to hint', async () => {
		const err = await openAndCatch({ success: false, message: 'Your pipeline is not running', code: 'TASK_NOT_REGISTERED' });

		expect(err).toBeInstanceOf(PipeException);
		expect(err.message).toBe('Your pipeline is not running');
		expect(err.message).not.toMatch(/Common causes/);
		expect(err.code).toBe('TASK_NOT_REGISTERED');
		expect(err.hint).toMatch(/^Common causes:/);
	});

	it('falls back to a generic message when the server sends none', async () => {
		const err = await openAndCatch({ success: false });

		expect(err.message).toBe('Failed to open a data pipe.');
		expect(err.code).toBeUndefined();
		expect(err.hint).toMatch(/^Common causes:/);
	});
});

/** Two refused parameters as the server names them: the public name, and why in words that never quote the value. */
const REJECTIONS = [
	{ name: 'linkValidity', reason: '"linkValidity" must be one of [300, 900, 3600]' },
	{ name: 'zzbad', reason: 'not a parameter of this pipeline' },
];

/** A `TASK_PARAM_REJECTED` packet as the server sends it. */
function paramRefusal(extra: Record<string, unknown> = {}): Record<string, unknown> {
	return {
		success: false,
		message: "params rejected on 'acme.return_media.webhook_1' (your sent pipeline on @me): linkValidity, zzbad",
		code: 'TASK_PARAM_REJECTED',
		errors: REJECTIONS,
		...extra,
	};
}

describe('a parameter refusal', () => {
	it('carries each reason by public name, the name the Python SDK reads, malformed entries left out', () => {
		expect(new PipeException(paramRefusal()).errors).toEqual(REJECTIONS);
		const noisy = new PipeException(paramRefusal({ errors: [...REJECTIONS, { name: 'x' }, { name: 7, reason: 'r' }, 'y', null] }));
		expect(noisy.errors).toEqual(REJECTIONS);
	});

	it("reads no other packet's errors: a validation's are not a parameter refusal", () => {
		expect(new DAPException({ message: 'invalid', code: 'NODE_NOT_ENTITLED', errors: [{ name: 'x', reason: 'y' }] }).errors).toEqual([]);
		expect(new DAPException({ message: 'boom' }).errors).toEqual([]);
		expect(new PipeException(paramRefusal({ errors: 'linkValidity' })).errors).toEqual([]);
	});

	it('reaches the caller of open() with every reason', async () => {
		const err = await openAndCatch(paramRefusal());

		expect(err.code).toBe('TASK_PARAM_REJECTED');
		expect(err.errors).toEqual(REJECTIONS);
	});

	it('is printed by the CLI one line per refused parameter, a refusal of the params as a whole by its reason alone', async () => {
		const errors: string[] = [];
		jest.spyOn(console, 'error').mockImplementation((...args: unknown[]) => {
			errors.push(args.map(String).join(' '));
		});
		// The command's force-exit timer never fires under fake timers, and is cleared after
		jest.useFakeTimers({ doNotFake: ['nextTick', 'queueMicrotask', 'setImmediate'] });
		try {
			const refused = new PipeException(paramRefusal({ errors: [...REJECTIONS, { name: '', reason: 'params is not a mapping' }] }));
			await runCliCommand({}, async () => {
				throw refused;
			});
			expect(errors).toEqual([`Error: ${refused.message}`, '  linkValidity: "linkValidity" must be one of [300, 900, 3600]', '  zzbad: not a parameter of this pipeline', '  params is not a mapping']);
			expect(process.exitCode).toBe(1);
		} finally {
			jest.clearAllTimers();
			jest.useRealTimers();
			jest.restoreAllMocks();
			process.exitCode = 0;
		}
	});
});

describe('RocketRideClient.chat() failure', () => {
	/** A real client whose pipe open() always fails with the given DAP response. */
	function clientThatFailsOpen(response: Record<string, unknown>): RocketRideClient {
		const client = new RocketRideClient({ env: {} });
		const stub = client as unknown as Record<string, unknown>;
		stub.buildRequest = () => ({ seq: 1, type: 'request', command: 'rrext_process' });
		stub.request = async () => response;
		stub.didFail = (r: Record<string, unknown>) => r.success === false;
		return client;
	}

	/** Run chat() against a stub and return whatever it threw. */
	async function chatAndCatch(client: RocketRideClient, question: Question): Promise<unknown> {
		try {
			await client.chat({ token: 'tk_dead', question });
		} catch (err) {
			return err;
		}
		throw new Error('expected chat() to reject');
	}

	it('rethrows the typed PipeException so chat callers keep code and hint', async () => {
		const caught = await chatAndCatch(clientThatFailsOpen(notRunning), new Question());

		expect(caught).toBeInstanceOf(PipeException);
		const e = caught as PipeException;
		expect(e.message).toBe('Your pipeline is not running');
		expect(e.code).toBe('TASK_NOT_REGISTERED');
		expect(e.hint).toContain('Common causes:');
	});

	it('still normalises a non-DAP failure from the pipe to a plain Error', async () => {
		// The failure has to come from inside the pipe interaction: a guard that
		// trips before the pipe exists would exercise the catch without ever
		// reaching the code path this test is about.
		const client = new RocketRideClient({ env: {} });
		const stub = client as unknown as Record<string, unknown>;
		stub.buildRequest = () => ({ seq: 1, type: 'request', command: 'rrext_process' });
		stub.request = async () => {
			throw new Error('socket closed');
		};
		stub.didFail = (r: Record<string, unknown>) => r.success === false;

		const caught = await chatAndCatch(client, new Question());

		expect(caught).toBeInstanceOf(Error);
		expect(caught).not.toBeInstanceOf(DAPException);
		expect((caught as Error).message).toBe('socket closed');
	});

	it('refuses a broken turn rule before it opens a pipe', async () => {
		const client = new RocketRideClient({ env: {} });
		(client as unknown as Record<string, unknown>).pipe = async () => {
			throw new Error('a pipe was opened');
		};
		const question = new Question();
		question.addMessage({ role: 'user', content: 'hi' });
		question.addMessage({ role: 'assistant', content: 'cut off at max_tokens' });

		const caught = await chatAndCatch(client, question);

		expect((caught as Error).message).toBe('the last message must be a user message');
	});
});

describe('RocketRideClient.call() failure', () => {
	it('throws a CommandException that keeps the server code', async () => {
		const client = new RocketRideClient({ env: {} });
		const stub = client as unknown as Record<string, unknown>;
		stub.request = async () => ({ success: false, message: 'acme.echo is not published to you', code: 'NODE_NOT_ENTITLED' });

		const caught = await client.call('execute', { pipeline: {} }).catch((e: unknown) => e);

		expect(caught).toBeInstanceOf(CommandException);
		expect(caught).toBeInstanceOf(Error);
		expect((caught as CommandException).code).toBe('NODE_NOT_ENTITLED');
		expect((caught as CommandException).message).toBe('acme.echo is not published to you');
	});
});

describe('RocketRideClient.validate() and restart() failure', () => {
	const notEntitled = { success: false, message: 'acme.echo is not published to you', code: 'NODE_NOT_ENTITLED' };

	function refusingClient(): RocketRideClient {
		const client = new RocketRideClient({ env: {} });
		(client as unknown as Record<string, unknown>).request = async () => notEntitled;
		return client;
	}

	it('validate() keeps the server code', async () => {
		const caught = await refusingClient()
			.validate({ pipeline: { schema: 2, components: [] } })
			.catch((e: unknown) => e);

		expect(caught).toBeInstanceOf(CommandException);
		expect((caught as CommandException).code).toBe('NODE_NOT_ENTITLED');
		expect((caught as CommandException).message).toBe('Pipeline validation failed: acme.echo is not published to you');
	});

	it('use() refused for credentials carries the nodes and the page', async () => {
		const client = new RocketRideClient({ env: {} });
		const missing = [
			{ node: 'qdrant_1', title: 'Product docs', type: 'qdrant', label: 'Qdrant', reason: 'no_connection_name', text: 'names no connection' },
			{ node: 'qdrant_2', title: 'Qdrant', type: 'qdrant', label: 'Qdrant', name: 'Vectors', reason: 'not_allowed', level: 'user', scopes: [{ field: 'collection', value: 'docs' }], credentialId: 'row-1', text: 'Vectors (yours) does not allow docs' },
		];
		const authUrl = 'https://app.example.com/?appid=rocketride.pipeBuilder&settings=agent-connections%3Aagents';
		(client as unknown as Record<string, unknown>).request = async () => ({ success: false, message: 'The pipeline cannot start', code: 'TASK_AUTH_REQUIRED', missing, authUrl });

		const caught = await client.use({ pipeline: { schema: 2, project_id: 'docBrain', source: 'webhook_1', components: [] } }).catch((e: unknown) => e);

		expect(caught).toBeInstanceOf(CommandException);
		const e = caught as CommandException;
		expect(e.code).toBe('TASK_AUTH_REQUIRED');
		expect(e.missing).toEqual(missing);
		expect(e.authUrl).toBe(authUrl);
	});

	it('validate() keeps the nodes of the credential refusal it rewrites the message of', async () => {
		const client = new RocketRideClient({ env: {} });
		const missing = [{ node: 'q', title: 'Qdrant', type: 'qdrant', label: 'Qdrant', name: 'Vectors', reason: 'name_not_found', text: 'no Qdrant connection called "Vectors" is available to you' }];
		(client as unknown as Record<string, unknown>).request = async () => ({ success: false, message: 'refused', code: 'TASK_AUTH_REQUIRED', missing });

		const caught = (await client.validate({ pipeline: { schema: 2, components: [] } }).catch((e: unknown) => e)) as CommandException;

		expect(caught.missing).toEqual(missing);
		// A server with no public origin sends no page
		expect(caught.authUrl).toBeUndefined();
	});

	it('restart() keeps the server code', async () => {
		const caught = await refusingClient()
			.restart({ token: 'tk', projectId: 'p', source: 's', pipeline: {} })
			.catch((e: unknown) => e);

		expect(caught).toBeInstanceOf(CommandException);
		expect((caught as CommandException).code).toBe('NODE_NOT_ENTITLED');
	});

	it.each([[{}], [{ token: undefined }], [{ token: '' }]])('restart() without the control id (%j) is refused before anything is sent', async (missing) => {
		// `token` is optional in the type (SDK 1.x code still compiles) and required to run
		const client = refusingClient();
		let sent = 0;
		(client as unknown as Record<string, unknown>).request = async () => {
			sent += 1;
			return notEntitled;
		};

		const caught = await client.restart({ projectId: 'p', source: 's', pipeline: {}, ...missing }).catch((e: unknown) => e);

		expect(caught).toBeInstanceOf(Error);
		expect(caught).not.toBeInstanceOf(CommandException);
		expect((caught as Error).message).toContain('getTaskToken');
		expect(sent).toBe(0);
	});

	it('ping(), validate(), restart(), and setEvents() preserve ConnectionException on transport loss', async () => {
		const client = new RocketRideClient({ env: {} });
		const drop = new ConnectionException({ message: 'Connection closed unexpectedly' });
		(client as unknown as Record<string, unknown>).request = async () => {
			throw drop;
		};

		for (const call of [
			() => client.ping(),
			() => client.validate({ pipeline: { schema: 2, components: [] } }),
			() => client.restart({ token: 'tk', projectId: 'p', source: 's', pipeline: {} }),
			// A pipe's own subscription goes straight out
			() => client.setEvents('tk', ['apaevt_status_update'], 7),
		]) {
			const caught = await call().catch((e: unknown) => e);
			expect(caught).toBe(drop);
		}

		// A whole-task subscription is kept for the next login while no session is live (it is replayed
		// then); once the session is live, a transport lost under its request is still a ConnectionException
		const internals = client as unknown as Record<string, unknown>;
		internals.isConnected = () => true;
		internals._monitorSessionLive = true;
		const caught = await client.setEvents('tk', ['apaevt_status_update']).catch((e: unknown) => e);
		expect(caught).toBe(drop);
	});
});

describe('every refused command keeps the server code', () => {
	const refusal = { success: false, message: 'refused', code: 'TASK_NOT_REGISTERED' };

	function refusingClient(): RocketRideClient {
		const client = new RocketRideClient({ env: {} });
		(client as unknown as Record<string, unknown>).request = async () => refusal;
		return client;
	}

	async function refusedBy(run: () => Promise<unknown>): Promise<CommandException> {
		const caught = await run().catch((e: unknown) => e);
		expect(caught).toBeInstanceOf(CommandException);
		expect((caught as CommandException).code).toBe('TASK_NOT_REGISTERED');
		return caught as CommandException;
	}

	it('terminate()', async () => {
		expect((await refusedBy(() => refusingClient().terminate('tk'))).message).toBe('refused');
	});

	it('getTaskStatus()', async () => {
		expect((await refusedBy(() => refusingClient().getTaskStatus('tk'))).message).toBe('refused');
	});

	it('ping()', async () => {
		expect((await refusedBy(() => refusingClient().ping('tk'))).message).toBe('Ping failed: refused');
	});

	it('setEvents()', async () => {
		expect((await refusedBy(() => refusingClient().setEvents('tk', ['summary'], 1))).message).toBe('Event subscription failed: refused');
	});

	it('setEvents() without a pipeId', async () => {
		// The subscription goes out only on a live monitor session
		const client = refusingClient();
		Object.assign(client as unknown as Record<string, unknown>, { isConnected: () => true, _monitorSessionLive: true });
		expect((await refusedBy(() => client.setEvents('tk', ['summary']))).message).toBe('Event subscription failed: refused');
	});

	it("a pipe's open() whose SSE subscription is refused", async () => {
		const client = refusingClient();
		let opened = false;
		(client as unknown as Record<string, unknown>).request = async () => {
			if (opened) return refusal;
			opened = true;
			return { success: true, body: { pipeId: 1, traceId: 'tr' } };
		};
		const pipe = new DataPipe(client, 'tk', {}, 'text/plain', undefined, async () => undefined);
		const caught = await pipe.open().catch((e: unknown) => e);
		expect(caught).toBeInstanceOf(PipeException);
		expect((caught as PipeException).code).toBe('TASK_NOT_REGISTERED');
		expect((caught as PipeException).message).toBe('Failed to subscribe to SSE events for this data pipe.\n\nEvent subscription failed: refused');
	});

	it('fsRead()', async () => {
		expect((await refusedBy(() => refusingClient().fsRead('h1'))).message).toBe('refused');
	});

	it('fsReadMany()', async () => {
		expect((await refusedBy(() => refusingClient().fsReadMany(['a.txt']))).message).toBe('refused');
	});

	it('getServerInfo()', async () => {
		const proto = RocketRideClient.prototype as unknown as Record<string, unknown>;
		const saved = { attach: proto.attach, request: proto.request, disconnect: proto.disconnect };
		proto.attach = async () => undefined;
		proto.request = async () => refusal;
		proto.disconnect = async () => undefined;
		try {
			expect((await refusedBy(() => RocketRideClient.getServerInfo('http://localhost:1'))).message).toBe('refused');
		} finally {
			Object.assign(proto, saved);
		}
	});
});
