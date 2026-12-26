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
 * The converted LLM schemas refuse a config `apikey` and Ollama's refuses a
 * config `serverbase`: the chat pipeline carries neither. `connectChatLLM`
 * makes a connection of the caller's own from the env key (Ollama's from the
 * env host, as its server address), under a name of its own, and the
 * pipeline's LLM node names it (`"connection": "<name>"`). The Python side is
 * `tests/test_chat_pipeline_connection.py`.
 */

import { describe, it, expect, beforeEach, afterEach } from '@jest/globals';
import type { RocketRideClient } from '../src/client';
import { connectChatLLM, getChatPipeline } from './chat.pipeline';

/** A stand-in key: nothing is sent anywhere. */
const DUMMY = 'sk-test-dummy'; // gitleaks:allow

/** The provider variables the chat pipeline reads. */
const VARIABLES = ['ROCKETRIDE_OPENAI_KEY', 'ROCKETRIDE_ANTHROPIC_KEY', 'ROCKETRIDE_GEMINI_KEY', 'ROCKETRIDE_OLLAMA_HOST'];

/** A client whose `credentials` records what it was asked. */
function makeClient(refuseDelete = false): { client: RocketRideClient; calls: unknown[][] } {
	const calls: unknown[][] = [];
	const credentials = {
		create: async (params: Record<string, unknown>) => {
			calls.push(['create', params]);
			return { id: 'cred-1' };
		},
		delete: async (credentialId: string) => {
			calls.push(['delete', credentialId]);
			if (refuseDelete) throw new Error('keyring unavailable');
		},
	};
	return { client: { credentials } as unknown as RocketRideClient, calls };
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
	])('makes a %s connection of type %s, which %s names', async (variable, type, node) => {
		process.env[variable] = DUMMY;
		expect(getChatPipeline().components.find((component) => component.id === node)?.config).not.toHaveProperty('apikey');

		const { client, calls } = makeClient();
		const llm = await connectChatLLM(client);
		expect(calls).toHaveLength(1);
		expect(calls[0][0]).toBe('create');
		expect(calls[0][1]).toEqual({ type, scope: 'user', name: llm.connection, secretFields: { apikey: DUMMY } });

		// The node names the connection; nothing else of the pipeline changes
		const named = getChatPipeline(llm.connection).components.find((component) => component.id === node);
		expect(named?.config).toMatchObject({ connection: llm.connection });
		expect(named?.config).not.toHaveProperty('apikey');

		await llm.disconnect();
		expect(calls[1]).toEqual(['delete', 'cred-1']);
	});

	it('makes a Google connection in its apiKey mode from the Gemini key, which llm_gemini_1 names', async () => {
		process.env.ROCKETRIDE_GEMINI_KEY = DUMMY;
		expect(getChatPipeline().components.find((component) => component.id === 'llm_gemini_1')?.config).not.toHaveProperty('apikey');

		const { client, calls } = makeClient();
		const llm = await connectChatLLM(client);
		// The mode is stated on the connection, and the key is stored under that mode
		expect(calls).toEqual([['create', { type: 'google', scope: 'user', name: llm.connection, secretFields: { 'apiKey.apikey': DUMMY }, fields: { credentialMode: 'apiKey' } }]]);

		const named = getChatPipeline(llm.connection).components.find((component) => component.id === 'llm_gemini_1');
		expect(named?.config).toEqual({ model: 'models/gemini-helium', connection: llm.connection });

		await llm.disconnect();
		expect(calls[1]).toEqual(['delete', 'cred-1']);
	});

	it('raises a removal that fails in teardown', async () => {
		process.env.ROCKETRIDE_OPENAI_KEY = DUMMY;
		const { client } = makeClient(true);
		const llm = await connectChatLLM(client);
		await expect(llm.disconnect()).rejects.toThrow('keyring unavailable');
	});

	it('makes an Ollama connection holding the env host and no key, which llm_ollama_1 names', async () => {
		process.env.ROCKETRIDE_OLLAMA_HOST = 'http://localhost:11434';
		expect(getChatPipeline().components.find((component) => component.id === 'llm_ollama_1')?.config).not.toHaveProperty('serverbase');

		const { client, calls } = makeClient();
		const llm = await connectChatLLM(client);
		expect(calls).toEqual([['create', { type: 'ollama', scope: 'user', name: llm.connection, secretFields: {}, fields: { serverbase: 'http://localhost:11434' } }]]);

		// The node names the connection and holds no server address of its own
		const named = getChatPipeline(llm.connection).components.find((component) => component.id === 'llm_ollama_1');
		expect(named?.config).toEqual({ model: 'qwen3.8:latest', connection: llm.connection });

		await llm.disconnect();
		expect(calls[1]).toEqual(['delete', 'cred-1']);
	});
});
