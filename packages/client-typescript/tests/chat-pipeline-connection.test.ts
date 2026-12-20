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
 * The live chat tests' LLM node runs on a keyring connection, never a config key — no server required.
 *
 * The converted LLM schemas refuse a config `apikey`: the chat pipeline
 * carries none, and `connectChatLLM` makes a connection from the env key and
 * chooses it for the node (`use`) under the run's `<developerId>.<project id>` key. The Python
 * side is `tests/test_chat_pipeline_connection.py`.
 */

import { describe, it, expect, beforeEach, afterEach, jest } from '@jest/globals';
import type { RocketRideClient } from '../src/client';
import { connectChatLLM, getChatPipeline } from './chat.pipeline';

/** A stand-in key: nothing is sent anywhere. */
const DUMMY = 'sk-test-dummy'; // gitleaks:allow

/** The provider variables the chat pipeline reads. */
const VARIABLES = ['ROCKETRIDE_OPENAI_KEY', 'ROCKETRIDE_ANTHROPIC_KEY', 'ROCKETRIDE_GEMINI_KEY', 'ROCKETRIDE_OLLAMA_HOST'];

/** A client whose `credentials` records what it was asked. */
function makeClient(refuseUse = false, refuseDelete = false): { client: RocketRideClient; calls: unknown[][] } {
	const calls: unknown[][] = [];
	const credentials = {
		create: async (params: Record<string, unknown>) => {
			calls.push(['create', params]);
			return { id: 'cred-1' };
		},
		use: async (agentKey: string, nodeId: string, credentialId: string | null) => {
			calls.push(['use', agentKey, nodeId, credentialId]);
			if (refuseUse) throw new Error('That connection is not yours to use');
			return { agentKey, nodeId, choice: credentialId };
		},
		delete: async (credentialId: string) => {
			calls.push(['delete', credentialId]);
			if (refuseDelete) throw new Error('keyring unavailable');
		},
	};
	// Signed in to an organization whose developer id is acme
	const getAccountInfo = () => ({ organization: { developerId: 'acme' } });
	return { client: { credentials, getAccountInfo } as unknown as RocketRideClient, calls };
}

describe('the chat pipeline LLM connection', () => {
	let saved: Record<string, string | undefined>;

	beforeEach(() => {
		saved = Object.fromEntries(VARIABLES.map((name) => [name, process.env[name]]));
		for (const name of VARIABLES) delete process.env[name];
	});

	afterEach(() => {
		for (const name of VARIABLES) {
			if (saved[name] === undefined) delete process.env[name];
			else process.env[name] = saved[name];
		}
	});

	it.each([
		['ROCKETRIDE_OPENAI_KEY', 'openai', 'llm_openai_1'],
		['ROCKETRIDE_ANTHROPIC_KEY', 'anthropic', 'llm_anthropic_1'],
		['ROCKETRIDE_GEMINI_KEY', 'gemini', 'llm_gemini_1'],
	])('makes a %s connection of type %s and chooses it for %s', async (variable, type, node) => {
		process.env[variable] = DUMMY;
		const llm = getChatPipeline().components.find((component) => component.id === node);
		expect(llm?.config).not.toHaveProperty('apikey');

		const { client, calls } = makeClient();
		const disconnect = await connectChatLLM(client, 'ts-chat-1234');
		expect(calls[0][0]).toBe('create');
		expect(calls[0][1]).toMatchObject({ type, scope: 'user', secretFields: { apikey: DUMMY } });
		expect(calls[1]).toEqual(['use', 'acme.ts-chat-1234', node, 'cred-1']);

		await disconnect();
		expect(calls[2]).toEqual(['delete', 'cred-1']);
	});

	it('removes a connection that could not be chosen, and rethrows', async () => {
		process.env.ROCKETRIDE_OPENAI_KEY = DUMMY;
		const { client, calls } = makeClient(true);
		await expect(connectChatLLM(client, 'ts-chat-1234')).rejects.toThrow('not yours to use');
		expect(calls.map((call) => call[0])).toEqual(['create', 'use', 'delete']);
		expect(calls[2]).toEqual(['delete', 'cred-1']);
	});

	it('raises a removal that fails in teardown', async () => {
		process.env.ROCKETRIDE_OPENAI_KEY = DUMMY;
		const { client } = makeClient(false, true);
		const disconnect = await connectChatLLM(client, 'ts-chat-1234');
		await expect(disconnect()).rejects.toThrow('keyring unavailable');
	});

	it('keeps the use error when the rollback removal fails too, and names the connection left, never the key', async () => {
		process.env.ROCKETRIDE_OPENAI_KEY = DUMMY;
		const { client } = makeClient(true, true);
		const logged: string[] = [];
		const log = jest.spyOn(console, 'log').mockImplementation((message: unknown) => {
			logged.push(String(message));
		});
		try {
			await expect(connectChatLLM(client, 'ts-chat-1234')).rejects.toThrow('not yours to use');
		} finally {
			log.mockRestore();
		}
		expect(logged.some((line) => line.includes('cred-1') && line.includes('delete it by hand'))).toBe(true);
		expect(logged.some((line) => line.includes(DUMMY))).toBe(false);
	});

	it("keeps the choice under the run's token, which the server makes the spec's project_id, never the pipeline's own", async () => {
		process.env.ROCKETRIDE_OPENAI_KEY = DUMMY;
		const { client, calls } = makeClient();
		await connectChatLLM(client, 'ts-chat-1234');
		const use = calls.find((call) => call[0] === 'use')!;
		expect(use[1]).toBe('acme.ts-chat-1234');
		expect(use[1]).not.toBe(`acme.${getChatPipeline().project_id}`);
	});

	it('makes no connection for Ollama', async () => {
		process.env.ROCKETRIDE_OLLAMA_HOST = 'http://localhost:11434';
		const { client, calls } = makeClient();
		await (await connectChatLLM(client, 'ts-chat-1234'))();
		expect(calls).toEqual([]);
	});
});
