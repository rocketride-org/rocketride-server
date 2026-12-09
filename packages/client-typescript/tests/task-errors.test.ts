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

import { DataPipe, RocketRideClient } from '../src/client/client';
import { CONNECTIONS_LANDING_SECTION, CommandException, DAPException, PipeException, agentConnectionsSection } from '../src/client/exceptions';
import { Question } from '../src/client/schema/Question';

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

	it('exposes the names the packet lists, in its order', () => {
		const e = new CommandException({ message: 'other values', code: 'TASK_ENV_CHANGED', names: ['ROCKETRIDE_TONE', 'ROCKETRIDE_KEY'] });

		expect(e.names).toEqual(['ROCKETRIDE_TONE', 'ROCKETRIDE_KEY']);
	});

	it('reads names as an empty list when the packet lists none', () => {
		// Absent, not a list, or a list with no strings: every exception still has the field
		expect(new DAPException({ message: 'boom' }).names).toEqual([]);
		expect(new DAPException({ message: 'boom', names: 'ROCKETRIDE_A' }).names).toEqual([]);
		expect(new DAPException({ message: 'boom', names: ['ROCKETRIDE_A', 7, null] }).names).toEqual(['ROCKETRIDE_A']);
	});

	it('keeps names an own field, so it crosses a bus that copies own fields', () => {
		const e = new CommandException({ message: 'other values', code: 'TASK_ENV_CHANGED', names: ['ROCKETRIDE_TONE'] });

		expect(Object.keys(e)).toContain('names');
		expect(JSON.parse(JSON.stringify(e)).names).toEqual(['ROCKETRIDE_TONE']);
	});

	it('reads missing as an empty list, and authUrl and pipelineKey as absent, when the packet has none', () => {
		const e = new DAPException({ message: 'boom' });

		expect(e.missing).toEqual([]);
		expect(e.authUrl).toBeUndefined();
		expect(e.pipelineKey).toBeUndefined();
		expect(new DAPException({ message: 'boom', missing: 'qdrant_1', authUrl: 7, pipelineKey: '' }).missing).toEqual([]);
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
			missing: [{ node: 'a', type: 'qdrant', reason: 'r', extra: 1, text: '"a" (qdrant: r)' }, { node: 'b', type: 'qdrant' }, null, 'c', { node: 'd', type: 'qdrant', reason: 'r', scopes: ['x', 2], credentialId: 5, text: 7 }],
		});

		// The node's sentence (text) is carried as the server sent it; one that is no string is dropped
		expect(e.missing).toEqual([
			{ node: 'a', type: 'qdrant', reason: 'r', text: '"a" (qdrant: r)' },
			{ node: 'd', type: 'qdrant', reason: 'r', scopes: ['x'] },
		]);
	});

	it('keeps the credential refusal fields own fields, so they cross a bus that copies own fields', () => {
		const e = new CommandException({ message: 'refused', code: 'TASK_AUTH_REQUIRED', missing: [{ node: 'a', type: 'qdrant', reason: 'r' }], authUrl: 'https://h/?settings=x', pipelineKey: 'dev:p' });

		expect(Object.keys(e)).toEqual(expect.arrayContaining(['missing', 'authUrl', 'pipelineKey']));
		expect(JSON.parse(JSON.stringify(e))).toMatchObject({ missing: [{ node: 'a', type: 'qdrant', reason: 'r' }], authUrl: 'https://h/?settings=x', pipelineKey: 'dev:p' });
	});

	it("names the Settings sections an authUrl opens exactly as the server writes them (packages/ai's CONNECTIONS_LANDING_SECTION and connections_url)", () => {
		// The landing, and an agent's section with its key escaped as encodeURIComponent escapes it
		expect(CONNECTIONS_LANDING_SECTION).toBe('agent-connections:agents');
		expect(agentConnectionsSection('dev:docBrain')).toBe('agent-connections:agent:dev%3AdocBrain');
		expect(agentConnectionsSection('acme.docBrain')).toBe('agent-connections:agent:acme.docBrain');
		expect(agentConnectionsSection("app:acme.docs/p_1-x.y!~*'() z")).toBe("agent-connections:agent:app%3Aacme.docs%2Fp_1-x.y!~*'()%20z");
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

	it('convert() keeps the server code', async () => {
		const caught = await refusingClient()
			.convert({ pipeline: { components: [] } })
			.catch((e: unknown) => e);

		expect(caught).toBeInstanceOf(CommandException);
		expect((caught as CommandException).code).toBe('NODE_NOT_ENTITLED');
		expect((caught as CommandException).message).toBe('Pipeline conversion failed: acme.echo is not published to you');
	});

	it('use() refused for other environment values keeps TASK_ENV_CHANGED', async () => {
		const client = new RocketRideClient({ env: {} });
		const message = 'Task "acme.docBrain.webhook_1" is already running with other values of ROCKETRIDE_TONE: restart the task to apply the new ones, or pass useExisting to use it as it runs';
		(client as unknown as Record<string, unknown>).request = async () => ({ success: false, message, code: 'TASK_ENV_CHANGED' });

		const caught = await client.use({ pipeline: { schema: 2, project_id: 'docBrain', source: 'webhook_1', components: [] } }).catch((e: unknown) => e);

		expect(caught).toBeInstanceOf(CommandException);
		expect((caught as CommandException).code).toBe('TASK_ENV_CHANGED');
		expect((caught as CommandException).message).toContain('ROCKETRIDE_TONE');
		// A server that predates the list sends none: the field reads empty
		expect((caught as CommandException).names).toEqual([]);
	});

	it('use() refused for other environment values carries the variable names', async () => {
		const client = new RocketRideClient({ env: {} });
		const message = 'Task "acme.docBrain.webhook_1" is already running with other values of ROCKETRIDE_TONE, ROCKETRIDE_MODEL: restart the task to apply the new ones, or pass useExisting to use it as it runs';
		(client as unknown as Record<string, unknown>).request = async () => ({ success: false, message, code: 'TASK_ENV_CHANGED', names: ['ROCKETRIDE_MODEL', 'ROCKETRIDE_TONE'] });

		const caught = await client.use({ pipeline: { schema: 2, project_id: 'docBrain', source: 'webhook_1', components: [] } }).catch((e: unknown) => e);

		expect(caught).toBeInstanceOf(CommandException);
		expect((caught as CommandException).code).toBe('TASK_ENV_CHANGED');
		expect((caught as CommandException).names).toEqual(['ROCKETRIDE_MODEL', 'ROCKETRIDE_TONE']);
	});

	it('validate() keeps the names of the packet it rewrites the message of', async () => {
		const client = new RocketRideClient({ env: {} });
		(client as unknown as Record<string, unknown>).request = async () => ({ success: false, message: 'refused', code: 'TASK_ENV_CHANGED', names: ['ROCKETRIDE_A'] });

		const caught = await client.validate({ pipeline: { schema: 2, components: [] } }).catch((e: unknown) => e);

		expect((caught as CommandException).names).toEqual(['ROCKETRIDE_A']);
	});

	it('use() refused for credentials carries the nodes, the page and the agent', async () => {
		const client = new RocketRideClient({ env: {} });
		const missing = [
			{ node: 'qdrant_1', type: 'qdrant', reason: 'no connection chosen' },
			{ node: 'qdrant_2', type: 'qdrant', reason: 'needs additional access', scopes: ['docs'], credentialId: 'row-1' },
		];
		const authUrl = 'https://app.example.com/?appid=rocketride.pipeBuilder&settings=agent-connections%3Aagent%3Adev%253AdocBrain';
		(client as unknown as Record<string, unknown>).request = async () => ({ success: false, message: 'The pipeline needs a credential', code: 'TASK_AUTH_REQUIRED', missing, authUrl, pipelineKey: 'dev:docBrain' });

		const caught = await client.use({ pipeline: { schema: 2, project_id: 'docBrain', source: 'webhook_1', components: [] } }).catch((e: unknown) => e);

		expect(caught).toBeInstanceOf(CommandException);
		const e = caught as CommandException;
		expect(e.code).toBe('TASK_AUTH_REQUIRED');
		expect(e.missing).toEqual(missing);
		expect(e.authUrl).toBe(authUrl);
		expect(e.pipelineKey).toBe('dev:docBrain');
	});

	it('validate() keeps the nodes of the credential refusal it rewrites the message of', async () => {
		const client = new RocketRideClient({ env: {} });
		(client as unknown as Record<string, unknown>).request = async () => ({ success: false, message: 'refused', code: 'TASK_AUTH_REQUIRED', missing: [{ node: 'q', type: 'qdrant', reason: 'no connection chosen' }], pipelineKey: 'dev:p' });

		const caught = (await client.validate({ pipeline: { schema: 2, components: [] } }).catch((e: unknown) => e)) as CommandException;

		expect(caught.missing).toEqual([{ node: 'q', type: 'qdrant', reason: 'no connection chosen' }]);
		expect(caught.pipelineKey).toBe('dev:p');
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
});
