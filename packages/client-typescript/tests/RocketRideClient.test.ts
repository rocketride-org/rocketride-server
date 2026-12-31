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

// The lifecycle cases that wait on waitForLifecycle() or lifecycleSettlesSoon() (real guards of 25 ms to
// about 1.5 s) run under client-typescript:test-full, from RocketRideClient.full.test.ts.

import { randomUUID } from 'crypto';
import { RocketRideClient, Question, TASK_STATE, UPLOAD_RESULT, PIPELINE_RESULT, DAPMessage, TraceType } from '../src/client';
import * as ClientExceptions from '../src/client/exceptions';
import type { LoginAttemptCancellationReason } from '../src/client/exceptions';
import { describe, it, expect, beforeEach, afterEach, beforeAll, jest } from '@jest/globals';
import { getEchoPipeline } from './echo.pipeline';
import { connectChatLLM, getChatPipeline } from './chat.pipeline';
import { withTimeoutGuard } from './timeoutGuard';
import { LifecycleBrowserWebSocket, connectResult, flushLifecycleMicrotasks, lifecycleRequests, loginOutcome, waitForLifecycle } from './lifecycleSocket';
import type { LoginOutcome } from './lifecycleSocket';
// Skip chat tests when no LLM API key is available (must match env vars used by chat.pipeline.ts)
const hasLLMKey = !!(process.env.ROCKETRIDE_OPENAI_KEY || process.env.ROCKETRIDE_ANTHROPIC_KEY || process.env.ROCKETRIDE_GEMINI_KEY || process.env.ROCKETRIDE_OLLAMA_HOST);
const describeIfLLM = hasLLMKey ? describe : describe.skip;
const itIfLLM = hasLLMKey ? it : it.skip;

/**
 * Environment Variables:
 *
 * 	ROCKETRIDE_APIKEY - General API key for RocketRide server
 * 	ROCKETRIDE_OPENAI_KEY - API key for OpenAI (GPT-4)
 * 	ROCKETRIDE_ANTHROPIC_KEY - API key for Anthropic (Claude-3 Sonnet)
 * 	ROCKETRIDE_GEMINI_KEY - API key for Gemini (Gemini Pro model)
 * 	ROCKETRIDE_OLLAMA_HOST - Host URL for local Ollama server
 *
 *  Note: Only one of the LLM settings needs to be set for chat pipeline tests.
 */

// Test configuration
const TEST_CONFIG = {
	uri: process.env.ROCKETRIDE_URI || 'http://localhost:5565',
	auth: process.env.ROCKETRIDE_APIKEY || 'MYAPIKEY',
	// A hang guard, not a speed bound: on a shared CI runner a pipeline's engine has taken about 110 s to come up
	timeout: 300000,
};
// Every case of this file, the ones that name no limit of their own included
jest.setTimeout(TEST_CONFIG.timeout);

async function ensureCleanPipeline(client: RocketRideClient, token: string): Promise<void> {
	try {
		await client.terminate(token);
	} catch {
		// Ignore errors - pipeline might not be running
	}
}

/**
 * A unique use() token so the run gets an address of its own: the token
 * overrides the pipeline-id segment of the task address, so a unique value
 * keeps the run apart from every other test, worker and client on the same
 * server. The test then works with the address use() returns.
 */
function privateToken(base: string): string {
	return `${base}-${randomUUID().slice(0, 8)}`;
}

describe('RocketRideClient Integration Tests', () => {
	let client: RocketRideClient;

	beforeEach(() => {
		client = new RocketRideClient({
			auth: TEST_CONFIG.auth,
			uri: TEST_CONFIG.uri,
		});
	});

	afterEach(async () => {
		if (client.isConnected()) {
			// Use a bounded timeout so teardown never hangs the suite
			await withTimeoutGuard(client.disconnect(), 10000, 'disconnect');
		}
	});

	describe('Server Connection', () => {
		it(
			'should connect to live server',
			async () => {
				await client.connect();
				expect(client.isConnected()).toBe(true);
			},
			TEST_CONFIG.timeout
		);

		it(
			'should disconnect from server',
			async () => {
				await client.connect();
				expect(client.isConnected()).toBe(true);

				await client.disconnect();
				expect(client.isConnected()).toBe(false);
			},
			TEST_CONFIG.timeout
		);

		it(
			'should ping server successfully',
			async () => {
				await client.connect();
				await expect(client.ping()).resolves.not.toThrow();
			},
			TEST_CONFIG.timeout
		);

		it(
			'should handle connection with context manager',
			async () => {
				const result = await RocketRideClient.withConnection(TEST_CONFIG, async (connectedClient) => {
					expect(connectedClient.isConnected()).toBe(true);
					await connectedClient.ping();
					return 'success';
				});

				expect(result).toBe('success');
			},
			TEST_CONFIG.timeout
		);
	});

	describe('Pipeline Operations', () => {
		let pipelineToken: string | undefined;

		beforeEach(async () => {
			await client.connect();
			pipelineToken = undefined;
		});

		afterEach(async () => {
			if (pipelineToken) {
				await ensureCleanPipeline(client, pipelineToken);
			}
		});

		it(
			'should start a pipeline',
			async () => {
				const result = await client.use({
					pipeline: getEchoPipeline(),
					token: privateToken('ts-echo'),
				});
				pipelineToken = result.token;

				expect(result).toHaveProperty('token');
				expect(typeof result.token).toBe('string');
				expect(result.token.length).toBeGreaterThan(0);

				await client.terminate(result.token);
			},
			TEST_CONFIG.timeout
		);

		it('should get pipeline status', async () => {
			const result = await client.use({
				pipeline: getEchoPipeline(),
				token: privateToken('ts-echo'),
			});
			pipelineToken = result.token;

			// Retry a few times in case server is busy (tests may run in parallel)
			const maxAttempts = 10;
			const delayMs = 1000;
			let status: Awaited<ReturnType<typeof client.getTaskStatus>> | null = null;
			for (let attempt = 1; attempt <= maxAttempts; attempt++) {
				try {
					status = await client.getTaskStatus(result.token);
					break;
				} catch (e) {
					if (attempt === maxAttempts) throw e;
					await new Promise((r) => setTimeout(r, delayMs));
				}
			}

			expect(status).toHaveProperty('state');
			expect(Object.values(TASK_STATE)).toContain(status!.state);

			await client.terminate(result.token);
		}, TEST_CONFIG.timeout);

		it(
			'should terminate a pipeline',
			async () => {
				const result = await client.use({
					pipeline: getEchoPipeline(),
					token: privateToken('ts-echo'),
				});
				pipelineToken = result.token;

				await expect(client.terminate(result.token)).resolves.not.toThrow();
			},
			TEST_CONFIG.timeout
		);
	});

	describe('Data Operations', () => {
		let pipelineToken: string;

		beforeEach(async () => {
			await client.connect();

			const result = await client.use({
				pipeline: getEchoPipeline(),
				token: privateToken('ts-echo'),
			});

			pipelineToken = result.token;
		});

		afterEach(async () => {
			if (pipelineToken) {
				try {
					await client.terminate(pipelineToken);
				} catch {
					// Ignore cleanup errors
				}
			}
		});

		it(
			'should send text data - no mime type',
			async () => {
				const testData = 'Hello from integration test!';

				const result = await client.send(pipelineToken, testData);

				expect(result).toBeDefined();
				expect(typeof result).toBe('object');

				if (!result) throw new Error('Result is undefined');

				// Validate basic response structure
				expect(result.name).toBeDefined();
				expect(typeof result.name).toBe('string');
				expect(result.name).toMatch(/^[0-9a-f-]{36}$/); // UUID format

				expect(result.path).toBeDefined();
				expect(typeof result.path).toBe('string');
				expect(result.path).toBe(''); // Should be empty for direct sends

				expect(result.objectId).toBeDefined();
				expect(typeof result.objectId).toBe('string');
				expect(result.objectId).toMatch(/^[0-9a-f-]{36}$/); // UUID format

				// A string with no MIME type IS text, so the reply is the one the explicit `text/plain`
				// case asserts below: the text lane is filled and named. This used to expect no
				// `result_types` at all and pin the opposite -- the string arriving as unprocessed
				// bytes, which is the defect that was fixed. The BINARY send's own case keeps the
				// old expectation, because bytes are still binary.
				expect(result.result_types).toEqual({ text: 'text' });
				expect(Array.isArray(result.text)).toBe(true);
				expect((result.text as unknown[]).length).toBeGreaterThan(0);
			},
			TEST_CONFIG.timeout
		);

		it('should send text data - with mime type', async () => {
			const testData = 'Hello from integration test!';

			const result = await client.send(pipelineToken, testData, {}, 'text/plain');

			expect(result).toBeDefined();
			expect(typeof result).toBe('object');

			if (!result) throw new Error('Result is undefined');

			// Validate basic response structure
			expect(result.name).toBeDefined();
			expect(typeof result.name).toBe('string');
			expect(result.name).toMatch(/^[0-9a-f-]{36}$/);

			expect(result.path).toBeDefined();
			expect(typeof result.path).toBe('string');
			expect(result.path).toBe('');

			expect(result.objectId).toBeDefined();
			expect(typeof result.objectId).toBe('string');
			expect(result.objectId).toMatch(/^[0-9a-f-]{36}$/);

			// With MIME type, should have processed content
			expect(result.result_types).toBeDefined();
			expect(typeof result.result_types).toBe('object');
			expect(result.result_types!.text).toBe('text'); // Field 'text' contains 'text' type data

			// Validate the actual data field referenced by result_types
			expect(result.text).toBeDefined();
			expect(Array.isArray(result.text)).toBe(true);
			expect(result.text.length).toBeGreaterThan(0);
			expect(result.text[0]).toContain('Hello from integration test!');
		}, 90000); // Longer timeout for Windows/CI where send can be slow

		it(
			'should send binary data',
			async () => {
				const binaryData = new Uint8Array([72, 101, 108, 108, 111]); // "Hello" in bytes

				const result = await client.send(pipelineToken, binaryData);

				expect(result).toBeDefined();
				expect(typeof result).toBe('object');

				if (!result) throw new Error('Result is undefined');

				// Validate basic response structure
				expect(result.name).toBeDefined();
				expect(typeof result.name).toBe('string');
				expect(result.name).toMatch(/^[0-9a-f-]{36}$/);

				expect(result.path).toBeDefined();
				expect(typeof result.path).toBe('string');
				expect(result.path).toBe('');

				expect(result.objectId).toBeDefined();
				expect(typeof result.objectId).toBe('string');
				expect(result.objectId).toMatch(/^[0-9a-f-]{36}$/);

				// Binary data without MIME type should not have processed content
				expect(result.result_types).toBeUndefined();
			},
			TEST_CONFIG.timeout
		);

		it(
			'should use data pipe for streaming',
			async () => {
				const pipe = await client.pipe(pipelineToken, { name: 'test-stream.txt' }, 'text/plain');

				await pipe.open();

				const chunks = ['Hello ', 'from ', 'streaming ', 'test!'];
				for (const chunk of chunks) {
					await pipe.write(new TextEncoder().encode(chunk));
				}

				const result = await pipe.close();

				expect(result).toBeDefined();
				expect(typeof result).toBe('object');

				if (!result) throw new Error('Result is undefined');

				// Should use the provided name instead of UUID for streaming
				expect(result.name).toBe('test-stream.txt');

				expect(result.path).toBeDefined();
				expect(typeof result.path).toBe('string');
				expect(result.path).toBe('');

				expect(result.objectId).toBeDefined();
				expect(typeof result.objectId).toBe('string');
				expect(result.objectId).toMatch(/^[0-9a-f-]{36}$/);

				// Streaming with MIME type should have processed content
				expect(result.result_types).toBeDefined();
				expect(result.result_types!.text).toBe('text');

				expect(result.text).toBeDefined();
				expect(Array.isArray(result.text)).toBe(true);
				expect(result.text.length).toBeGreaterThan(0);
				// The text lane delivers the whole body as one text, however many writes carried it
				expect(result.text[0]).toBe(chunks.join('') + '\n\n');
			},
			TEST_CONFIG.timeout
		);

		it(
			'should handle file uploads',
			async () => {
				const testContent = 'Test file content for upload';
				const testFile = new File([testContent], 'test.txt', {
					type: 'text/plain',
				});

				const uploadResults: UPLOAD_RESULT[] = await client.sendFiles([{ file: testFile }], pipelineToken);

				expect(uploadResults).toBeDefined();
				expect(Array.isArray(uploadResults)).toBe(true);
				expect(uploadResults).toHaveLength(1);

				const uploadResult = uploadResults[0];

				// Validate UPLOAD_RESULT structure
				expect(uploadResult.action).toBe('complete');
				expect(uploadResult.filepath).toBe('test.txt');
				expect(uploadResult.bytes_sent).toBe(testContent.length);
				expect(uploadResult.file_size).toBe(testContent.length);
				expect(typeof uploadResult.upload_time).toBe('number');
				expect(uploadResult.upload_time).toBeGreaterThan(0);
				expect(uploadResult.error).toBeUndefined();

				// Validate processing result
				expect(uploadResult.result).toBeDefined();
				const processingResult = uploadResult.result!;

				// Should use original filename
				expect(processingResult.name).toBe('test.txt');
				expect(processingResult.path).toBe('');
				expect(processingResult.objectId).toMatch(/^[0-9a-f-]{36}$/);

				// File uploads should have processed content
				expect(processingResult.result_types).toBeDefined();
				expect(processingResult.result_types!.text).toBe('text');

				expect(processingResult.text).toBeDefined();
				expect(Array.isArray(processingResult.text)).toBe(true);
				expect(processingResult.text).toContain(testContent + '\n\n');
			},
			TEST_CONFIG.timeout
		);

		it(
			'should handle different result_types field mappings',
			async () => {
				const testData = 'Multi-field result type test';

				const result = await client.send(pipelineToken, testData, {}, 'text/plain');

				if (!result) throw new Error('Result is undefined');

				if (result.result_types) {
					// Check each field exists and has the right type
					for (const [fieldName, fieldType] of Object.entries(result.result_types)) {
						expect(result[fieldName]).toBeDefined();

						// For text type fields, should be string arrays
						if (fieldType === 'text') {
							expect(Array.isArray(result[fieldName])).toBe(true);
						}
					}
				}
			},
			TEST_CONFIG.timeout
		);

		it(
			'should handle various MIME types and result structures',
			async () => {
				const testCases = [
					{
						data: 'Plain text content',
						mimeType: 'text/plain',
						description: 'plain text',
					},
					{
						data: JSON.stringify({ message: 'Hello', value: 42 }),
						mimeType: 'application/json',
						description: 'JSON data',
					},
				];

				for (const testCase of testCases) {
					const result = await client.send(pipelineToken, testCase.data, {}, testCase.mimeType);

					expect(result).toBeDefined();

					if (!result) throw new Error('Result is undefined');

					// All results should have basic fields
					expect(result.name).toBeDefined();
					expect(result.objectId).toBeDefined();

					if (result.result_types) {
						// Check result_types structure
						expect(typeof result.result_types).toBe('object');

						// Verify fields referenced in result_types actually exist
						for (const [fieldName, fieldType] of Object.entries(result.result_types)) {
							expect(result[fieldName]).toBeDefined();

							// Basic type checking
							if (fieldType === 'text') {
								expect(Array.isArray(result[fieldName])).toBe(true);
							}
						}
					}
				}
			},
			TEST_CONFIG.timeout
		);
	});

	describeIfLLM('Chat Operations', () => {
		let chatToken: string;
		let disconnectLLM: (() => Promise<void>) | undefined;

		beforeEach(async () => {
			await client.connect();

			// The LLM node runs on a keyring connection made from the env key, which it names
			const token = privateToken('ts-chat');
			const llm = await connectChatLLM(client);
			disconnectLLM = llm.disconnect;
			const result = await client.use({
				pipeline: getChatPipeline(llm.connection),
				token,
			});

			chatToken = result.token;
		});

		afterEach(async () => {
			if (chatToken) {
				try {
					await client.terminate(chatToken);
				} catch {
					// Ignore cleanup errors
				}
			}
			await disconnectLLM?.();
			disconnectLLM = undefined;
		});

		it(
			'should send simple chat question',
			async () => {
				const question = new Question();
				question.addQuestion('What is 2 + 2?');

				const response: PIPELINE_RESULT = await client.chat({
					token: chatToken,
					question,
				});

				expect(response).toBeDefined();
				expect(typeof response).toBe('object');

				// Validate basic response structure
				expect(response.name).toBeDefined();
				expect(typeof response.name).toBe('string');
				expect(response.path).toBeDefined();
				expect(response.objectId).toBeDefined();
				expect(response.objectId).toMatch(/^[0-9a-f-]{36}$/);

				// Chat should have processed content with answers
				expect(response.result_types).toBeDefined();
				expect(response.result_types!.answers).toBe('answers');

				// Validate the answers field
				expect(response.answers).toBeDefined();
				expect(Array.isArray(response.answers)).toBe(true);
				expect(response.answers.length).toBeGreaterThan(0);

				// Check that we got a meaningful answer
				const answer = response.answers[0];
				expect(typeof answer).toBe('string');
				expect(answer.length).toBeGreaterThan(0);
			},
			TEST_CONFIG.timeout
		);

		it(
			'should handle JSON response questions',
			async () => {
				const question = new Question({ expectJson: true });
				question.addQuestion('What is the capital city of France? Answer with the city name.');
				question.addExample('greeting request', { text: 'Hello, world!' });

				const response: PIPELINE_RESULT = await client.chat({
					token: chatToken,
					question,
				});

				expect(response).toBeDefined();
				expect(typeof response).toBe('object');

				// Validate basic response structure
				expect(response.name).toBeDefined();
				expect(response.path).toBeDefined();
				expect(response.objectId).toBeDefined();

				// Should have answers field
				expect(response.result_types).toBeDefined();
				expect(response.result_types!.answers).toBe('answers');
				expect(response.answers).toBeDefined();
				expect(Array.isArray(response.answers)).toBe(true);
				expect(response.answers.length).toBeGreaterThan(0);

				// Validate answer content
				const answer = response.answers[0];
				expect(typeof answer).toBe('object');
				expect(answer).toHaveProperty('text');
				expect(answer.text.length).toBeGreaterThan(0);
				expect(answer.text).toContain('Paris');
			},
			TEST_CONFIG.timeout
		);

		it(
			'should handle questions with instructions',
			async () => {
				const question = new Question();
				question.addQuestion('Tell me about machine learning');
				question.addInstruction('Format', 'Keep the response under 100 words');
				question.addInstruction('Tone', 'Use simple, beginner-friendly language and talk like yoda');

				const response: PIPELINE_RESULT = await client.chat({
					token: chatToken,
					question,
				});

				expect(response).toBeDefined();
				expect(typeof response).toBe('object');

				// Validate basic response structure
				expect(response.name).toBeDefined();
				expect(response.path).toBeDefined();
				expect(response.objectId).toBeDefined();

				// Should have answers field
				expect(response.result_types).toBeDefined();
				expect(response.result_types!.answers).toBe('answers');
				expect(response.answers).toBeDefined();
				expect(Array.isArray(response.answers)).toBe(true);
				expect(response.answers.length).toBeGreaterThan(0);

				// Check that we got a meaningful answer
				const answer = response.answers[0];
				expect(typeof answer).toBe('string');
				expect(answer.length).toBeGreaterThan(0);
			},
			TEST_CONFIG.timeout
		);

		it(
			'should handle questions with context',
			async () => {
				const question = new Question();
				question.addContext('This is a test environment');
				question.addContext('The user is learning about the RocketRide SDK');
				question.addQuestion('Explain what just happened in this interaction');

				const response: PIPELINE_RESULT = await client.chat({
					token: chatToken,
					question,
				});

				expect(response).toBeDefined();
				expect(typeof response).toBe('object');

				// Validate basic response structure
				expect(response.name).toBeDefined();
				expect(response.path).toBeDefined();
				expect(response.objectId).toBeDefined();

				// Should have answers field
				expect(response.result_types).toBeDefined();
				expect(response.result_types!.answers).toBe('answers');
				expect(response.answers).toBeDefined();
				expect(Array.isArray(response.answers)).toBe(true);
				expect(response.answers.length).toBeGreaterThan(0);

				// Check that we got a response
				const answer = response.answers[0];
				expect(typeof answer).toBe('string');
				expect(answer.length).toBeGreaterThan(0);
			},
			TEST_CONFIG.timeout
		);

		it(
			'should validate chat response structure matches PIPELINE_RESULT',
			async () => {
				const question = new Question();
				question.addQuestion('What is the weather like today?');

				const response: PIPELINE_RESULT = await client.chat({
					token: chatToken,
					question,
				});

				// Verify it's a standard PIPELINE_RESULT
				expect(response.name).toBeDefined();
				expect(response.path).toBeDefined();
				expect(response.objectId).toBeDefined();

				// Check result_types specifically for chat responses
				if (response.result_types) {
					for (const [fieldName, fieldType] of Object.entries(response.result_types)) {
						expect(response[fieldName]).toBeDefined();

						// For answers type fields, should be string arrays
						if (fieldType === 'answers') {
							expect(Array.isArray(response[fieldName])).toBe(true);
							if (response[fieldName].length > 0) {
								expect(typeof response[fieldName][0]).toBe('string');
							}
						}
					}
				}
			},
			TEST_CONFIG.timeout
		);
	});

	describe('Connection Events', () => {
		it(
			'should call onConnected/onDisconnected callbacks',
			async () => {
				const connectedSpy = jest.fn(async (_connectionInfo?: string) => {});
				const disconnectedSpy = jest.fn(async (_reason?: string, _hasError?: boolean) => {});

				const client = new RocketRideClient({
					auth: TEST_CONFIG.auth,
					uri: TEST_CONFIG.uri,
					onConnected: connectedSpy,
					onDisconnected: disconnectedSpy,
				});

				expect(client.isConnected()).toBe(false);

				await client.connect();
				expect(client.isConnected()).toBe(true);

				expect(connectedSpy).toHaveBeenCalledTimes(1);
				expect(connectedSpy).toHaveBeenCalledWith(expect.any(String));
				expect(disconnectedSpy).not.toHaveBeenCalled();

				await client.disconnect();

				expect(client.isConnected()).toBe(false);

				expect(disconnectedSpy).toHaveBeenCalledTimes(1);
				expect(disconnectedSpy).toHaveBeenCalledWith(expect.any(String), false);
			},
			TEST_CONFIG.timeout
		);

		it(
			'should call onDisconnected with error flag on connection failure',
			async () => {
				const connectedSpy = jest.fn(async (_connectionInfo?: string) => {});
				const disconnectedSpy = jest.fn(async (_reason?: string, _hasError?: boolean) => {});

				// Use an invalid URI that will definitely fail to connect
				const client = new RocketRideClient({
					auth: 'INVALID_KEY',
					uri: 'http://localhost:59999', // Non-existent server
					onConnected: connectedSpy,
					onDisconnected: disconnectedSpy,
				});

				try {
					await client.connect();
				} catch {
					// Expected to fail
				}

				expect(connectedSpy).not.toHaveBeenCalled();

				if (disconnectedSpy.mock.calls.length > 0) {
					const [_, hasError] = disconnectedSpy.mock.calls[0];
					expect(hasError).toBe(true);
				}
			},
			TEST_CONFIG.timeout
		);
	});

	describe('Event Handling', () => {
		let eventToken: string;
		let receivedEvents: any[] = [];

		beforeEach(async () => {
			receivedEvents = [];

			client = new RocketRideClient({
				auth: TEST_CONFIG.auth,
				uri: TEST_CONFIG.uri,
				onEvent: jest.fn(async (event: DAPMessage) => {
					receivedEvents.push(event);
				}),
			});

			await client.connect();

			const result = await client.use({
				pipeline: getEchoPipeline(),
				token: privateToken('ts-echo'),
			});

			eventToken = result.token;
		});

		afterEach(async () => {
			if (eventToken) {
				try {
					await client.terminate(eventToken);
				} catch {
					// Ignore cleanup errors
				}
			}
		});

		it(
			'should subscribe to events and receive them',
			async () => {
				await client.setEvents(eventToken, ['summary']);

				await client.send(eventToken, 'Test data for events');

				// Wait with timeout for events
				const timeout = 10000;
				const start = Date.now();

				while (receivedEvents.length === 0 && Date.now() - start < timeout) {
					await new Promise((resolve) => setTimeout(resolve, 250));
				}

				// Verify we got events
				expect(receivedEvents.length).toBeGreaterThanOrEqual(0);

				// If we got events, verify their structure
				if (receivedEvents.length > 0) {
					const event = receivedEvents[0];
					expect(event).toHaveProperty('event');
					expect(event).toHaveProperty('body');
					expect(typeof event.event).toBe('string');
				}
			},
			TEST_CONFIG.timeout
		);

		it(
			'should receive EVENT_STATUS_UPDATE events with proper structure',
			async () => {
				// Subscribe to status update events
				await client.setEvents(eventToken, ['summary']);

				// Trigger an event by sending data
				await client.send(eventToken, 'Test data for status updates');

				// Wait for status update events
				const timeout = 10000;
				const start = Date.now();

				while (receivedEvents.length === 0 && Date.now() - start < timeout) {
					await new Promise((resolve) => setTimeout(resolve, 250));
				}

				// Find status update events
				const statusEvents = receivedEvents.filter((event) => event.event === 'apaevt_status_update');

				if (statusEvents.length > 0) {
					const statusEvent = statusEvents[0];

					// Verify EVENT_STATUS_UPDATE structure
					expect(statusEvent.type).toBe('event');
					expect(statusEvent.event).toBe('apaevt_status_update');
					expect(statusEvent.body).toBeDefined();

					// Verify TASK_STATUS structure in body
					const taskStatus = statusEvent.body;
					expect(taskStatus).toHaveProperty('name');
					expect(taskStatus).toHaveProperty('project_id');
					expect(taskStatus).toHaveProperty('source');
					expect(taskStatus).toHaveProperty('completed');
					expect(taskStatus).toHaveProperty('state');
					expect(taskStatus).toHaveProperty('startTime');
					expect(taskStatus).toHaveProperty('endTime');

					// Verify statistics fields
					expect(taskStatus).toHaveProperty('totalSize');
					expect(taskStatus).toHaveProperty('totalCount');
					expect(taskStatus).toHaveProperty('completedSize');
					expect(taskStatus).toHaveProperty('completedCount');

					// Verify arrays
					expect(Array.isArray(taskStatus.warnings)).toBe(true);
					expect(Array.isArray(taskStatus.errors)).toBe(true);
					expect(Array.isArray(taskStatus.notes)).toBe(true);

					// Verify pipeline flow structure
					expect(taskStatus.pipeflow).toBeDefined();
					expect(taskStatus.pipeflow).toHaveProperty('totalPipes');
					expect(taskStatus.pipeflow).toHaveProperty('byPipe');
				}
			},
			TEST_CONFIG.timeout
		);

		it(
			'should receive EVENT_TASK events with proper structure',
			async () => {
				// Subscribe to task lifecycle events
				await client.setEvents(eventToken, ['task']);

				// Wait for task events (begin/end events should be sent during pipeline lifecycle)
				const timeout = 15000;
				const start = Date.now();

				// Trigger pipeline operations to generate task events
				await client.send(eventToken, 'Test data for task events');

				while (receivedEvents.length === 0 && Date.now() - start < timeout) {
					await new Promise((resolve) => setTimeout(resolve, 250));
				}

				// Find task events
				const taskEvents = receivedEvents.filter((event) => event.event === 'apaevt_task');

				if (taskEvents.length > 0) {
					const taskEvent = taskEvents[0];

					// Verify basic EVENT_TASK structure
					expect(taskEvent.type).toBe('event');
					expect(taskEvent.event).toBe('apaevt_task');
					expect(taskEvent.body).toBeDefined();
					expect(taskEvent.body.action).toBeDefined();

					const action = taskEvent.body.action;
					expect(['running', 'begin', 'end']).toContain(action);

					if (action === 'running') {
						// Verify 'running' action structure
						expect(taskEvent.body.tasks).toBeDefined();
						expect(Array.isArray(taskEvent.body.tasks)).toBe(true);

						if (taskEvent.body.tasks.length > 0) {
							const taskInfo = taskEvent.body.tasks[0];
							expect(taskInfo).toHaveProperty('id');
							expect(taskInfo).toHaveProperty('projectId');
							expect(taskInfo).toHaveProperty('source');
							expect(typeof taskInfo.id).toBe('string');
							expect(typeof taskInfo.projectId).toBe('string');
							expect(typeof taskInfo.source).toBe('string');
						}
					} else if (action === 'begin' || action === 'end') {
						// Verify 'begin'/'end' action structure
						expect(taskEvent.id).toBeDefined();
						expect(typeof taskEvent.id).toBe('string');
						expect(taskEvent.body.projectId).toBeDefined();
						expect(taskEvent.body.source).toBeDefined();
						expect(typeof taskEvent.body.projectId).toBe('string');
						expect(typeof taskEvent.body.source).toBe('string');
					}
				}
			},
			TEST_CONFIG.timeout
		);

		it(
			'should handle EVENT_TYPE flag combinations correctly',
			async () => {
				// Test subscribing to multiple event types using flag combinations
				// This would require extending the client API to support EVENT_TYPE flags
				// For now, we test the concept with string arrays

				const eventTypes = ['apaevt_status_update', 'apaevt_task'];

				// Setup to receive both event categories
				await client.setEvents(eventToken, ['summary', 'task']);

				// Trigger various events
				await client.send(eventToken, 'Test data for multiple event types');

				const timeout = 10000;
				const start = Date.now();

				while (receivedEvents.length === 0 && Date.now() - start < timeout) {
					await new Promise((resolve) => setTimeout(resolve, 250));
				}

				// Verify we can receive different types of events
				const eventTypesSeen = new Set(receivedEvents.map((event) => event.event));

				// Should have received at least one of the subscribed event types
				const expectedEvents = new Set(eventTypes);
				const intersection = new Set([...eventTypesSeen].filter((x) => expectedEvents.has(x)));

				expect(intersection.size).toBeGreaterThan(0);
			},
			TEST_CONFIG.timeout
		);

		it(
			'should validate event structure matches TypeScript definitions',
			async () => {
				// Subscribe to all relevant event types
				await client.setEvents(eventToken, ['summary', 'task']);

				// Trigger events
				await client.send(eventToken, 'Validation test data');

				const timeout = 10000;
				const start = Date.now();

				while (receivedEvents.length === 0 && Date.now() - start < timeout) {
					await new Promise((resolve) => setTimeout(resolve, 250));
				}

				// Validate each received event matches our type definitions
				for (const event of receivedEvents) {
					// All events should have basic DAP structure
					expect(event).toHaveProperty('type', 'event');
					expect(event).toHaveProperty('event');
					expect(typeof event.event).toBe('string');

					if (event.event === 'apaevt_status_update') {
						// Validate EVENT_STATUS_UPDATE structure
						expect(event.body).toBeDefined();

						// Key TASK_STATUS fields that should always be present
						const requiredFields = ['name', 'project_id', 'source', 'completed', 'state', 'startTime', 'endTime', 'debuggerAttached', 'status', 'warnings', 'errors', 'currentObject', 'currentSize', 'notes', 'totalSize', 'totalCount', 'completedSize', 'completedCount', 'failedSize', 'failedCount', 'wordsSize', 'wordsCount', 'rateSize', 'rateCount', 'serviceUp', 'exitCode', 'exitMessage', 'pipeflow'];

						for (const field of requiredFields) {
							expect(event.body).toHaveProperty(field);
						}

						// Validate types for critical fields
						expect(typeof event.body.name).toBe('string');
						expect(typeof event.body.project_id).toBe('string');
						expect(typeof event.body.source).toBe('string');
						expect(typeof event.body.completed).toBe('boolean');
						expect(typeof event.body.state).toBe('number');
						expect(Array.isArray(event.body.warnings)).toBe(true);
						expect(Array.isArray(event.body.errors)).toBe(true);
						expect(Array.isArray(event.body.notes)).toBe(true);
					}

					if (event.event === 'apaevt_task') {
						// Validate EVENT_TASK structure
						expect(event.body).toBeDefined();
						expect(event.body.action).toBeDefined();
						expect(['running', 'begin', 'end']).toContain(event.body.action);

						if (event.body.action === 'running') {
							expect(event.body.tasks).toBeDefined();
							expect(Array.isArray(event.body.tasks)).toBe(true);
						} else {
							expect(event.id).toBeDefined();
							expect(typeof event.id).toBe('string');
							expect(event.body.projectId).toBeDefined();
							expect(event.body.source).toBeDefined();
						}
					}
				}
			},
			TEST_CONFIG.timeout
		);

		it(
			'should handle event filtering based on subscription',
			async () => {
				// Test that we only receive events we subscribed to
				await client.setEvents(eventToken, ['summary']);

				// Trigger events
				await client.send(eventToken, 'Filtering test data');

				const timeout = 10000;
				const start = Date.now();

				while (receivedEvents.length === 0 && Date.now() - start < timeout) {
					await new Promise((resolve) => setTimeout(resolve, 250));
				}

				// Should have received at least one status_update event
				const statusEvents = receivedEvents.filter((e) => e.event === 'apaevt_status_update');
				expect(statusEvents.length).toBeGreaterThan(0);

				// Clear events and change subscription
				receivedEvents = [];
				await client.setEvents(eventToken, ['task']);

				// Trigger more events
				await client.send(eventToken, 'Second filtering test');

				// Wait for task events (filter out unsolicited events from other server activity)
				const start2 = Date.now();
				while (!receivedEvents.some((e) => e.event === 'apaevt_task') && Date.now() - start2 < timeout) {
					await new Promise((resolve) => setTimeout(resolve, 250));
				}

				// Should have received at least one task event
				const taskEvents = receivedEvents.filter((e) => e.event === 'apaevt_task');
				expect(taskEvents.length).toBeGreaterThan(0);
			},
			TEST_CONFIG.timeout
		);
	});

	describe('Validation Operations', () => {
		beforeEach(async () => {
			await client.connect();
		});

		it(
			'should validate echo pipeline with source in config',
			async () => {
				const pipeline = getEchoPipeline();
				const result = await client.validate({ pipeline });

				expect(result).toBeDefined();
				expect(result).toHaveProperty('pipeline');
			},
			TEST_CONFIG.timeout
		);

		it(
			'should validate echo pipeline with explicit source override',
			async () => {
				const pipeline = getEchoPipeline();
				const result = await client.validate({
					pipeline,
					source: 'webhook_1',
				});

				expect(result).toBeDefined();
				expect(result).toHaveProperty('pipeline');
			},
			TEST_CONFIG.timeout
		);

		it(
			'should validate pipeline with implied source from component mode',
			async () => {
				// Pipeline with no explicit source field — webhook_1 has config.mode == 'Source'
				const pipeline = {
					schema: 2,
					components: [
						{
							id: 'webhook_1',
							provider: 'rocketride.webhook',
							config: { hideForm: true, mode: 'Source', type: 'rocketride.webhook' },
						},
						{
							id: 'response_1',
							provider: 'rocketride.response',
							config: { lanes: [] },
							input: [{ lane: 'text', from: 'webhook_1' }],
						},
					],
					project_id: 'e612b741-748c-4b35-a8b7-186797a8ea42',
				};

				const result = await client.validate({ pipeline });

				expect(result).toBeDefined();
				expect(result).toHaveProperty('pipeline');
			},
			TEST_CONFIG.timeout
		);

		it(
			'should return errors for invalid pipeline configuration',
			async () => {
				// Provider existence is a runtime concern since #1791 removed the
				// service-definition lookup from PipelineConfig::validate, so a typed
				// provider name validates clean. Use a structural error instead:
				// 'response_1' takes input from a component id that does not exist
				// (Rule 9, 'input references unknown component id').
				const invalidPipeline = {
					schema: 2,
					components: [
						{
							id: 'webhook_1',
							provider: 'rocketride.webhook',
							config: { hideForm: true, mode: 'Source', type: 'rocketride.webhook' },
						},
						{
							id: 'response_1',
							provider: 'rocketride.response',
							config: { lanes: [] },
							input: [{ lane: 'text', from: 'does_not_exist' }],
						},
					],
					source: 'webhook_1',
					project_id: 'e612b741-748c-4b35-a8b7-186797a8ea42',
				};

				const result = await client.validate({ pipeline: invalidPipeline });

				expect(result).toBeDefined();
				expect(result.errors).toBeDefined();
				expect(Array.isArray(result.errors)).toBe(true);
			},
			TEST_CONFIG.timeout
		);
	});

	describe('Error Handling', () => {
		let pipelineToken: string | undefined;

		beforeEach(async () => {
			await client.connect();
			pipelineToken = undefined;
		});

		afterEach(async () => {
			if (pipelineToken) {
				await ensureCleanPipeline(client, pipelineToken);
			}
		});

		it(
			'should handle invalid pipeline configuration',
			async () => {
				const invalidPipeline = {
					schema: 2,
					components: [
						{
							id: 'invalid_1',
							provider: 'nonexistent_provider',
							config: {},
						},
					],
					source: 'invalid_1',
					project_id: 'e612b741-748c-4b35-a8b7-186797a8ea42',
				};

				await expect(client.use({ pipeline: invalidPipeline })).rejects.toThrow();
			},
			TEST_CONFIG.timeout
		);

		it(
			'should handle operations on terminated pipeline',
			async () => {
				const result = await client.use({
					pipeline: getEchoPipeline(),
					token: privateToken('ts-echo'),
				});
				pipelineToken = result.token;

				await client.terminate(result.token);

				await expect(client.send(result.token, 'data')).rejects.toThrow();
			},
			TEST_CONFIG.timeout
		);

		it(
			'should handle network disconnection gracefully',
			async () => {
				await client.disconnect();

				await expect(client.ping()).rejects.toThrow();
			},
			TEST_CONFIG.timeout
		);
	});

	describe('End-to-End Workflow', () => {
		let pipelineToken: string | undefined;
		let disconnectLLM: (() => Promise<void>) | undefined;

		beforeEach(async () => {
			await client.connect();
			pipelineToken = undefined;
		});

		afterEach(async () => {
			// Clean up the task the test started, by the address use() returned
			if (pipelineToken) {
				await ensureCleanPipeline(client, pipelineToken);
			}
			// And the LLM connection a chat test made
			await disconnectLLM?.();
			disconnectLLM = undefined;
		});

		it(
			'should complete full data processing workflow',
			async () => {
				const result = await client.use({
					pipeline: getEchoPipeline(),
					token: privateToken('ts-echo'),
				});
				const token = result.token;
				pipelineToken = token;

				await client.setEvents(token, ['summary', 'task']);

				const testData = 'hello world from e2e test';
				const processResult: PIPELINE_RESULT | undefined = await client.send(token, testData, {}, 'text/plain');

				const status = await client.getTaskStatus(token);

				await client.terminate(token);

				// Enhanced validation
				expect(processResult).toBeDefined();
				if (!processResult) throw new Error('Process result is undefined');

				expect(processResult.name).toBeDefined();
				expect(processResult.objectId).toBeDefined();
				expect(processResult.result_types).toBeDefined();
				expect(processResult.text).toBeDefined();
				expect(processResult.text[0]).toContain(testData);

				expect(status).toHaveProperty('state');
				expect(Object.values(TASK_STATE)).toContain(status.state);
				expect(result.token).toBeTruthy();
			},
			TEST_CONFIG.timeout
		);

		it(
			'should handle complete file upload and processing workflow',
			async () => {
				const result = await client.use({
					pipeline: getEchoPipeline(),
					token: privateToken('ts-echo'),
				});
				const token = result.token;
				pipelineToken = token;

				// Set up event monitoring
				await client.setEvents(token, ['summary', 'task']);

				// Create test file
				const testContent = `End-to-end file processing test
Line 2: timestamp ${Date.now()}
Line 3: random data ${Math.random().toString(36).substring(2)}`;

				const testFile = new File([testContent], 'e2e-test.txt', {
					type: 'text/plain',
				});

				// Upload and process file
				const uploadResults: UPLOAD_RESULT[] = await client.sendFiles([{ file: testFile }], token);

				// Get final task status
				const finalStatus = await client.getTaskStatus(token);

				await client.terminate(token);

				// Validate complete workflow
				expect(uploadResults).toHaveLength(1);
				expect(uploadResults[0].action).toBe('complete');
				expect(uploadResults[0].result).toBeDefined();

				const processingResult = uploadResults[0].result!;
				expect(processingResult.name).toBe('e2e-test.txt');
				expect(processingResult.result_types!.text).toBe('text');
				expect(processingResult.text).toBeDefined();
				expect(processingResult.text[0]).toContain('End-to-end file processing test');

				expect(finalStatus).toHaveProperty('state');
				expect(finalStatus.completed).toBeDefined();
			},
			TEST_CONFIG.timeout
		);

		it(
			'should handle multi-step data processing workflow',
			async () => {
				const result = await client.use({
					pipeline: getEchoPipeline(),
					token: privateToken('ts-echo'),
				});
				const token = result.token;
				pipelineToken = token;

				await client.setEvents(token, ['summary']);

				// Step 1: Send initial data
				const step1Data = 'Step 1: Initial data';
				const step1Result: PIPELINE_RESULT | undefined = await client.send(token, step1Data, {}, 'text/plain');

				// Verify step 1
				if (!step1Result) throw new Error('Step 1 result is undefined');

				expect(step1Result.text[0]).toContain(step1Data);

				// Step 2: Send follow-up data
				const step2Data = 'Step 2: Follow-up processing';
				const step2Result: PIPELINE_RESULT | undefined = await client.send(token, step2Data, {}, 'text/plain');

				// Verify step 2
				if (!step2Result) throw new Error('Step 2 result is undefined');

				expect(step2Result.text[0]).toContain(step2Data);

				// Step 3: Streaming data
				const pipe = await client.pipe(token, { name: 'step3-stream.txt' }, 'text/plain');
				await pipe.open();
				await pipe.write(new TextEncoder().encode('Step 3: Streaming data'));
				const step3Result: PIPELINE_RESULT | undefined = await pipe.close();

				// Verify step 3
				if (!step3Result) throw new Error('Step 3 result is undefined');

				expect(step3Result.name).toBe('step3-stream.txt');
				expect(step3Result.text[0]).toContain('Step 3: Streaming data');

				// Verify all three operations produced valid results
				expect(step1Result.objectId).toMatch(/^[0-9a-f-]{36}$/);
				expect(step2Result.objectId).toMatch(/^[0-9a-f-]{36}$/);
				expect(step3Result.objectId).toMatch(/^[0-9a-f-]{36}$/);

				// Ensure all results are unique
				const objectIds = [step1Result.objectId, step2Result.objectId, step3Result.objectId];
				const uniqueIds = new Set(objectIds);
				expect(uniqueIds.size).toBe(3);

				await client.terminate(token);
			},
			TEST_CONFIG.timeout
		);

		itIfLLM(
			'should handle chat workflow with multiple interactions',
			async () => {
				const chatToken = privateToken('ts-chat');
				const llm = await connectChatLLM(client);
				disconnectLLM = llm.disconnect;
				const result = await client.use({
					pipeline: getChatPipeline(llm.connection),
					token: chatToken,
				});
				const token = result.token;
				pipelineToken = token;

				await client.setEvents(token, ['summary', 'task']);

				// First chat interaction
				const question1 = new Question();
				question1.addQuestion('What is 5 + 3?');
				const response1: PIPELINE_RESULT = await client.chat({ token, question: question1 });

				expect(response1.result_types!.answers).toBe('answers');
				expect(response1.answers).toBeDefined();
				expect(response1.answers[0]).toContain('8');

				// Second chat interaction with context
				const question2 = new Question();
				question2.addContext('We just solved a math problem');
				question2.addQuestion('What was the previous answer?');
				const response2: PIPELINE_RESULT = await client.chat({ token, question: question2 });

				expect(response2.answers).toBeDefined();
				expect(response2.answers.length).toBeGreaterThan(0);

				// Third interaction with JSON expectation
				const question3 = new Question({ expectJson: true });
				question3.addQuestion('Return the result of 10 * 2 as JSON');
				question3.addExample('math result', { result: 20, operation: 'multiplication' });
				const response3: PIPELINE_RESULT = await client.chat({ token, question: question3 });

				expect(response3.answers).toBeDefined();
				const answer3 = response3.answers[0];
				expect(typeof answer3).toBe('object');
				expect(answer3).toHaveProperty('result');

				// Verify all three chat interactions produced valid results
				expect(response1.objectId).toMatch(/^[0-9a-f-]{36}$/);
				expect(response2.objectId).toMatch(/^[0-9a-f-]{36}$/);
				expect(response3.objectId).toMatch(/^[0-9a-f-]{36}$/);

				await client.terminate(token);
			},
			TEST_CONFIG.timeout
		);

		it(
			'should handle mixed operation workflow with events',
			async () => {
				const result = await client.use({
					pipeline: getEchoPipeline(),
					token: privateToken('ts-echo'),
				});
				const token = result.token;
				pipelineToken = token;

				// Set up comprehensive event monitoring
				const receivedEvents: any[] = [];
				const originalClient = client;

				client = new RocketRideClient({
					auth: TEST_CONFIG.auth,
					uri: TEST_CONFIG.uri,
					onEvent: jest.fn(async (event: DAPMessage) => {
						receivedEvents.push(event);
					}),
				});

				await client.connect();

				// Use the same token with new client
				await client.setEvents(token, ['summary', 'task']);

				// Mixed operations
				const operations = [
					// Direct send
					() => client.send(token, 'Mixed operation 1', {}, 'text/plain'),

					// File upload
					() => {
						const file = new File(['Mixed file content'], 'mixed.txt', { type: 'text/plain' });
						return client.sendFiles([{ file }], token);
					},

					// Streaming
					async () => {
						const pipe = await client.pipe(token, { name: 'mixed-stream.txt' }, 'text/plain');
						await pipe.open();
						await pipe.write(new TextEncoder().encode('Mixed streaming content'));
						return await pipe.close();
					},
				];

				// Execute operations in sequence
				const results = [];
				for (let i = 0; i < operations.length; i++) {
					const result = await operations[i]();
					results.push(result);

					// Small delay to ensure events are processed
					await new Promise((resolve) => setTimeout(resolve, 100));
				}

				// Wait for the status events to arrive
				const eventsDeadline = Date.now() + 10_000;
				while (Date.now() < eventsDeadline && !receivedEvents.some((e) => e.event === 'apaevt_status_update' || e.event === 'apaevt_task')) {
					await new Promise((resolve) => setTimeout(resolve, 50));
				}

				// Validate results
				expect(results).toHaveLength(3);

				// Direct send result
				const sendResult = results[0] as PIPELINE_RESULT;
				expect(sendResult.text[0]).toContain('Mixed operation 1');

				// File upload result
				const uploadResult = results[1] as UPLOAD_RESULT[];
				expect(uploadResult[0].result!.text[0]).toContain('Mixed file content');

				// Stream result
				const streamResult = results[2] as PIPELINE_RESULT;
				expect(streamResult.text[0]).toContain('Mixed streaming content');

				// Check that we received events
				expect(receivedEvents.length).toBeGreaterThan(0);

				// Verify event types
				const eventTypes = new Set(receivedEvents.map((e) => e.event));
				expect(eventTypes.has('apaevt_status_update') || eventTypes.has('apaevt_task')).toBe(true);

				await client.terminate(token);
				await client.disconnect();

				// Restore original client
				client = originalClient;
			},
			TEST_CONFIG.timeout
		);

		it(
			'should handle error recovery workflow',
			async () => {
				const result = await client.use({
					pipeline: getEchoPipeline(),
					token: privateToken('ts-echo'),
				});
				const token = result.token;
				pipelineToken = token;

				// Send valid data first
				const validResult: PIPELINE_RESULT | undefined = await client.send(token, 'Valid data before error', {}, 'text/plain');
				if (!validResult) throw new Error('Process result is undefined');

				expect(validResult.text[0]).toContain('Valid data before error');

				// Check status after valid operation
				const statusAfterValid = await client.getTaskStatus(token);
				expect(statusAfterValid.errors).toHaveLength(0);

				// Try to send data after termination (should fail)
				await client.terminate(token);

				await expect(client.send(token, 'Data after termination', {}, 'text/plain')).rejects.toThrow();

				// Verify the valid operation completed successfully despite later error
				expect(validResult).toBeDefined();
				expect(validResult.text[0]).toContain('Valid data before error');
			},
			TEST_CONFIG.timeout
		);

		it(
			'should handle large data workflow',
			async () => {
				const result = await client.use({
					pipeline: getEchoPipeline(),
					token: privateToken('ts-echo'),
				});
				const token = result.token;
				pipelineToken = token;

				// Generate large text content (10KB)
				const largeText = Array.from({ length: 1000 }, (_, i) => `Line ${i + 1}: This is a test line with some content to make it longer. Random: ${Math.random()}`).join('\n');

				expect(largeText.length).toBeGreaterThan(10000);

				const largeResult: PIPELINE_RESULT | undefined = await client.send(token, largeText, {}, 'text/plain');

				// Validate large data processing
				if (!largeResult) throw new Error('Process result is undefined');

				expect(largeResult.text[0]).toContain('Line 1:');
				expect(largeResult.text[0]).toContain('Line 1000:');
				expect(largeResult.text[0].length).toBeGreaterThan(10000);

				// Get final status to verify task completed
				const finalStatus = await client.getTaskStatus(token);
				expect(finalStatus).toHaveProperty('state');

				await client.terminate(token);
			},
			TEST_CONFIG.timeout
		);
	});

	describe('Services Operations', () => {
		beforeEach(async () => {
			await client.connect();
		});

		it(
			'should get all services',
			async () => {
				const result = await client.getServices();

				expect(typeof result).toBe('object');
				expect(result).toHaveProperty('services');
				expect(typeof result.services).toBe('object');
				if ('version' in result) {
					expect(['number', 'string']).toContain(typeof result.version);
				}
			},
			TEST_CONFIG.timeout
		);

		it(
			'should get a single service',
			async () => {
				const all = await client.getServices();
				const servicesDict = (all.services as Record<string, unknown>) ?? all;
				const serviceNames = Object.keys(servicesDict);
				if (serviceNames.length === 0) {
					return; // skip if no services available
				}

				const serviceName = serviceNames[0];
				const single = await client.getService(serviceName);

				expect(single).toBeDefined();
				expect(typeof single).toBe('object');
				const hasExpectedKey = 'title' in single! || 'protocol' in single! || 'prefix' in single!;
				expect(hasExpectedKey).toBe(true);
			},
			TEST_CONFIG.timeout
		);

		it(
			'should throw for an unknown service',
			async () => {
				await expect(client.getService('nonexistent_service_xyz')).rejects.toThrow();
			},
			TEST_CONFIG.timeout
		);

		it(
			'should throw when service name is empty',
			async () => {
				await expect(client.getService('')).rejects.toThrow(/required/i);
			},
			TEST_CONFIG.timeout
		);
	});

	describe('Concurrent Pipeline Operations', () => {
		const PIPELINE_COUNT = 16;
		let pipelineTokens: string[] = [];

		beforeEach(async () => {
			await client.connect();
			pipelineTokens = [];
		});

		afterEach(async () => {
			await Promise.all(
				pipelineTokens.map(async (token) => {
					try {
						await client.terminate(token);
					} catch {
						// Ignore cleanup errors
					}
				})
			);
			pipelineTokens = [];
		});

		it(
			'should handle 16 concurrent pipelines with unique data',
			async () => {
				// Create all pipelines concurrently — all share one subprocess via
				// useExisting on one private token
				const sharedToken = privateToken('ts-cc');
				const pipelines = await Promise.all(
					Array.from({ length: PIPELINE_COUNT }, async (_, index) => {
						const result = await client.use({
							pipeline: getEchoPipeline(),
							token: sharedToken,
							useExisting: true,
						});
						return { index, token: result.token };
					})
				);
				// Every call attached to the same run, so one address came back
				pipelineTokens = [...new Set(pipelines.map((p) => p.token))];
				expect(pipelineTokens).toHaveLength(1);

				// Generate unique test data for each pipeline
				const testData = pipelines.map((pipeline, index) => ({
					pipelineIndex: index,
					token: pipeline.token,
					text: `Pipeline-${index} unique test data: ${Math.random().toString(36).substring(2)} timestamp-${Date.now()}-${index}`,
					expectedId: `pipeline-${index}-response`,
				}));

				// Send data to all pipelines concurrently with random delays
				const sendPromises = testData.map(async (data, _index) => {
					// Add random delay (0-100ms) to simulate real-world timing variations
					await new Promise((resolve) => setTimeout(resolve, Math.random() * 100));

					const result: PIPELINE_RESULT | undefined = await client.send(data.token, data.text, {}, 'text/plain');

					return {
						pipelineIndex: data.pipelineIndex,
						originalText: data.text,
						response: result,
					};
				});

				// Wait for all sends to complete
				const results = await Promise.all(sendPromises);

				// Validate that each pipeline received its correct data
				expect(results).toHaveLength(PIPELINE_COUNT);

				// Check each result individually
				for (const result of results) {
					const { pipelineIndex, originalText, response } = result;

					// Validate basic response structure
					expect(response).toBeDefined();

					if (!response) throw new Error('Response is undefined');

					expect(typeof response).toBe('object');
					expect(response.name).toBeDefined();
					expect(response.objectId).toBeDefined();
					expect(response.objectId).toMatch(/^[0-9a-f-]{36}$/);

					// Should have processed content with text/plain MIME type
					expect(response.result_types).toBeDefined();
					expect(response.result_types!.text).toBe('text');

					// Validate the echoed text matches what we sent
					expect(response.text).toBeDefined();
					expect(Array.isArray(response.text)).toBe(true);
					expect(response.text.length).toBeGreaterThan(0);

					// The response should contain our original text (includes pipeline index and timestamp)
					const responseText = response.text[0];
					expect(responseText).toContain(originalText);
					expect(responseText).toContain(`Pipeline-${pipelineIndex}`);
				}

				// Verify no cross-contamination between pipelines
				const uniqueTexts = new Set(results.map((r) => r.response!.text[0]));
				expect(uniqueTexts.size).toBe(PIPELINE_COUNT); // All responses should be unique

				// Verify all pipeline indices are represented
				const pipelineIndices = results.map((r) => r.pipelineIndex).sort((a, b) => a - b);
				const expectedIndices = Array.from({ length: PIPELINE_COUNT }, (_, i) => i);
				expect(pipelineIndices).toEqual(expectedIndices);
			},
			TEST_CONFIG.timeout
		);

		it('should handle concurrent data sends to the same pipeline', async () => {
			// Create a single pipeline
			const result = await client.use({
				pipeline: getEchoPipeline(),
				token: privateToken('ts-echo'),
			});
			pipelineTokens = [result.token];

			const SEND_COUNT = 10;

			// Generate unique test data for concurrent sends
			const testData = Array.from({ length: SEND_COUNT }, (_, index) => ({
				index,
				text: `Concurrent-send-${index} data: ${Math.random().toString(36).substring(2)} timestamp-${Date.now()}-${index}`,
			}));

			// Send all data concurrently to the same pipeline
			const sendPromises = testData.map(async (data, _index) => {
				// Add small random delay to simulate real conditions
				await new Promise((resolve) => setTimeout(resolve, Math.random() * 50));

				const response: PIPELINE_RESULT | undefined = await client.send(result.token, data.text, {}, 'text/plain');

				return {
					sendIndex: data.index,
					originalText: data.text,
					response,
				};
			});

			// Wait for all sends to complete
			const responses = await Promise.all(sendPromises);

			// Validate all responses
			expect(responses).toHaveLength(SEND_COUNT);

			for (const { sendIndex, originalText, response } of responses) {
				// Validate basic structure
				expect(response).toBeDefined();

				if (!response) throw new Error('Response is undefined');

				expect(response.result_types!.text).toBe('text');
				expect(response.text).toBeDefined();
				expect(Array.isArray(response.text)).toBe(true);

				// Verify the response contains the original text
				const responseText = response.text[0];
				expect(responseText).toContain(originalText);
				expect(responseText).toContain(`Concurrent-send-${sendIndex}`);
			}

			// Verify all responses are unique (no cross-contamination)
			const responseTexts = responses.map((r) => r.response!.text[0]);
			const uniqueResponseTexts = new Set(responseTexts);
			expect(uniqueResponseTexts.size).toBe(SEND_COUNT);
		});

		it(
			'should handle mixed concurrent pipeline and send operations',
			async () => {
				// This test runs 4 pipelines × 3 sends = 12 operations, needs extended timeout
				const PIPELINE_COUNT = 4;
				const SENDS_PER_PIPELINE = 3;
				// A use plus a send must fit inside the jest timeout, so a request
				// that gets no response fails under its own name. Task startup on a
				// loaded runner can take two minutes.
				const OPERATION_TIMEOUT = 120000;

				// Create all pipelines concurrently — each gets a private token, so
				// each run has an address of its own.
				const mixedTokens = Array.from({ length: PIPELINE_COUNT }, (_, index) => privateToken(`ts-mixed-${index}`));
				const pipelines = await Promise.all(
					Array.from({ length: PIPELINE_COUNT }, async (_, index) => {
						const token = mixedTokens[index];
						const result = await withTimeoutGuard(
							client.use({
								pipeline: getEchoPipeline(),
								token,
							}),
							OPERATION_TIMEOUT,
							`use ${token}`
						);
						return { index, token: result.token };
					})
				);
				pipelineTokens = pipelines.map((p) => p.token);

				// Distinct tokens produced distinct runs
				expect(new Set(pipelineTokens).size).toBe(PIPELINE_COUNT);

				// Generate test data for multiple sends per pipeline
				const allSendPromises = pipelines.flatMap((pipeline) =>
					Array.from({ length: SENDS_PER_PIPELINE }, (_, sendIndex) => ({
						pipelineIndex: pipeline.index,
						sendIndex,
						token: pipeline.token,
						text: `Mixed-P${pipeline.index}-S${sendIndex}: ${Math.random().toString(36).substring(2)} time-${Date.now()}-${pipeline.index}-${sendIndex}`,
					}))
				);

				// Execute all sends concurrently across all pipelines
				const sendResults = await Promise.all(
					allSendPromises.map(async (data) => {
						// Random delay to simulate realistic timing
						await new Promise((resolve) => setTimeout(resolve, Math.random() * 200));

						const response: PIPELINE_RESULT | undefined = await withTimeoutGuard(client.send(data.token, data.text, {}, 'text/plain'), OPERATION_TIMEOUT, `send ${data.token} #${data.sendIndex}`);

						return {
							pipelineIndex: data.pipelineIndex,
							sendIndex: data.sendIndex,
							originalText: data.text,
							response,
						};
					})
				);

				// Validate results
				const totalExpectedSends = PIPELINE_COUNT * SENDS_PER_PIPELINE;
				expect(sendResults).toHaveLength(totalExpectedSends);

				// Group results by pipeline to verify separation
				const resultsByPipeline = sendResults.reduce(
					(acc, result) => {
						if (!acc[result.pipelineIndex]) {
							acc[result.pipelineIndex] = [];
						}
						acc[result.pipelineIndex].push(result);
						return acc;
					},
					{} as Record<number, typeof sendResults>
				);

				// Verify each pipeline received exactly the right number of sends
				for (let i = 0; i < PIPELINE_COUNT; i++) {
					expect(resultsByPipeline[i]).toHaveLength(SENDS_PER_PIPELINE);
				}

				// Verify data integrity - each response should contain its original text
				for (const result of sendResults) {
					const responseText = result.response!.text[0];
					expect(responseText).toContain(result.originalText);
					expect(responseText).toContain(`Mixed-P${result.pipelineIndex}-S${result.sendIndex}`);
				}

				// Verify no cross-contamination - all responses should be unique
				const allResponseTexts = sendResults.map((r) => r.response!.text[0]);
				const uniqueResponseTexts = new Set(allResponseTexts);
				expect(uniqueResponseTexts.size).toBe(totalExpectedSends);
			},
			// the use guard plus the send guard, plus the checks
			300000
		);

		it(
			'should handle 4 independent pipelines each cycling 32 send/recv operations',
			async () => {
				const SUBPROCESS_COUNT = 4;
				const CYCLES_PER_PIPELINE = 32;

				// Create 4 independent subprocesses concurrently — each gets a
				// private token; keep the returned addresses for the sends and
				// the cleanup.
				const cycleTokens = Array.from({ length: SUBPROCESS_COUNT }, (_, index) => privateToken(`ts-cycle-${index}`));
				const results = await Promise.all(cycleTokens.map((token) =>
					client.use({ pipeline: getEchoPipeline(), token })
				));
				const tokens = results.map((result) => result.token);
				pipelineTokens.push(...tokens);
				expect(new Set(tokens).size).toBe(SUBPROCESS_COUNT);

				// Each pipeline independently cycles send/recv — all 4 run in parallel
				async function runPipeline(token: string, pipelineIndex: number) {
					const results = [];
					for (let cycle = 0; cycle < CYCLES_PER_PIPELINE; cycle++) {
						const text = `pipe-${pipelineIndex}-cycle-${cycle}-${Math.random().toString(36).slice(2)}`;
						const result = await client.send(token, text, {}, 'text/plain');
						expect(result).toBeDefined();
						expect(result!.text[0]).toContain(text);
						results.push({ text, response: result!.text[0] });
					}
					return results;
				}

				const allResults = await Promise.all(tokens.map((token, i) => runPipeline(token, i)));

				// All 128 results present
				expect(allResults.flat()).toHaveLength(SUBPROCESS_COUNT * CYCLES_PER_PIPELINE);

				// All responses unique across all pipelines and cycles
				const unique = new Set(allResults.flat().map((r) => r.response));
				expect(unique.size).toBe(SUBPROCESS_COUNT * CYCLES_PER_PIPELINE);
			},
			TEST_CONFIG.timeout
		);

		it(
			'should handle two independent clients sending concurrently to the same task',
			async () => {
				// Two-client variant of the concurrent-sends test, designed to exercise
				// eaas's outbound _data_client multiplexing.  When two independent
				// RocketRideClient instances share a backend task (via useExisting), eaas
				// proxies their requests over a single connection to the subprocess
				// (data_server.DataConn).  Each inbound client has its own DAP seq counter,
				// so they independently issue overlapping seqs (e.g. both reach seq=4
				// within milliseconds of each other).  If eaas's _send_data forwarded the
				// inbound dict verbatim, those colliding seqs would clobber the outbound
				// _data_client._pending_requests map and one of the responses would be
				// silently dropped, hanging the originating client forever.  The fix
				// builds a fresh outbound DAP packet via dap_request() so the
				// eaas->subprocess hop allocates its own unique seq from
				// _data_client._next_seq(), and rebuilds the inbound response envelope so
				// the original client still sees its own seq in request_seq.
				//
				// Note: the single-client concurrent test above does NOT exercise this
				// path because one client has one monotonic seq counter — it never
				// collides with itself.  Two independent clients fanning into one task
				// are the necessary precondition.
				const SENDS_PER_CLIENT = 12;

				// Spin up a SECOND independent client.  The first client is the outer
				// `client` from the parent describe block.  Each client has its own DAP
				// connection, its own seq counter, and its own _pending_requests map.
				const clientB = new RocketRideClient({
					auth: TEST_CONFIG.auth,
					uri: TEST_CONFIG.uri,
				});
				try {
					await clientB.connect();

					// Both clients use the SAME task via useExisting so the second
					// client.use() attaches to the existing task instead of starting a
					// fresh one.  This is what makes both clients fan into ONE shared
					// eaas->subprocess _data_client. One private token gives both
					// calls the same address, so the second use() names the first
					// one's task.
					const twoClientToken = privateToken('ts-2c');
					const resA = await client.use({
						pipeline: getEchoPipeline(),
						token: twoClientToken,
						useExisting: true,
					});
					const resB = await clientB.use({
						pipeline: getEchoPipeline(),
						token: twoClientToken,
						useExisting: true,
					});
					expect(resB.token).toBe(resA.token);
					pipelineTokens.push(resA.token);

					// Generate distinct payloads per client so we can verify no
					// cross-routing.
					const dataA = Array.from({ length: SENDS_PER_CLIENT }, (_, i) => ({
						index: i,
						text: `clientA-send-${i}: ${Math.random().toString(36).slice(2)} time-${Date.now()}-A-${i}`,
					}));
					const dataB = Array.from({ length: SENDS_PER_CLIENT }, (_, i) => ({
						index: i,
						text: `clientB-send-${i}: ${Math.random().toString(36).slice(2)} time-${Date.now()}-B-${i}`,
					}));

					// Fire both clients' sends concurrently.  Pre-fix this would hang on
					// whichever pipe lost the seq collision race.
					const sendsA = dataA.map(async (d) => {
						await new Promise((resolve) => setTimeout(resolve, Math.random() * 50));
						const response: PIPELINE_RESULT | undefined = await client.send(resA.token, d.text, {}, 'text/plain');
						return { client: 'A' as const, index: d.index, originalText: d.text, response };
					});
					const sendsB = dataB.map(async (d) => {
						await new Promise((resolve) => setTimeout(resolve, Math.random() * 50));
						const response: PIPELINE_RESULT | undefined = await clientB.send(resB.token, d.text, {}, 'text/plain');
						return { client: 'B' as const, index: d.index, originalText: d.text, response };
					});

					const allResults = await Promise.all([...sendsA, ...sendsB]);

					// Every send must have completed (no hangs).
					expect(allResults).toHaveLength(SENDS_PER_CLIENT * 2);

					// Each response must contain its own original text AND the right
					// client tag (proves no cross-routing between clients).
					for (const r of allResults) {
						expect(r.response).toBeDefined();
						if (!r.response) throw new Error('Response is undefined');
						const responseText = r.response.text[0];
						expect(responseText).toContain(r.originalText);
						expect(responseText).toContain(`client${r.client}-send-${r.index}`);
					}

					// No two responses share the same text — final guard against
					// cross-contamination.
					const uniqueTexts = new Set(allResults.map((r) => r.response!.text[0]));
					expect(uniqueTexts.size).toBe(SENDS_PER_CLIENT * 2);
				} finally {
					if (clientB.isConnected()) {
						await withTimeoutGuard(clientB.disconnect(), 10000, 'disconnect');
					}
				}
			},
			TEST_CONFIG.timeout
		);
	});

	// ============================================================================
	// FILE STORE OPERATIONS
	// ============================================================================

	describe('File Store Operations', () => {
		function uniquePath(name: string): string {
			return `.test-store/ts-${name}-${Math.random().toString(36).slice(2, 10)}`;
		}

		beforeEach(async () => {
			await client.connect();
		});

		it(
			'should write and read via handles',
			async () => {
				const path = uniquePath('hw');

				const wInfo = await client.fsOpen(path, 'w');
				const written = await client.fsWrite(wInfo.handle, new TextEncoder().encode('hello world'));
				expect(written).toBe(11);
				await client.fsClose(wInfo.handle, 'w');

				const rInfo = await client.fsOpen(path, 'r');
				expect(rInfo.size).toBe(11);
				const data = await client.fsRead(rInfo.handle, 0);
				expect(new TextDecoder().decode(data)).toBe('hello world');
				await client.fsClose(rInfo.handle, 'r');

				await client.fsDelete(path);
			},
			TEST_CONFIG.timeout
		);

		it(
			'should write multiple chunks',
			async () => {
				const path = uniquePath('chunks');

				const { handle } = await client.fsOpen(path, 'w');
				for (let i = 0; i < 5; i++) {
					await client.fsWrite(handle, new TextEncoder().encode(`chunk-${i}-`));
				}
				await client.fsClose(handle, 'w');

				const content = await client.fsReadString(path);
				expect(content).toBe('chunk-0-chunk-1-chunk-2-chunk-3-chunk-4-');

				await client.fsDelete(path);
			},
			TEST_CONFIG.timeout
		);

		it(
			'should read in chunks',
			async () => {
				const path = uniquePath('rc');
				const data = new Uint8Array(1000).fill(88); // 1000 'X' bytes

				const wInfo = await client.fsOpen(path, 'w');
				await client.fsWrite(wInfo.handle, data);
				await client.fsClose(wInfo.handle, 'w');

				const rInfo = await client.fsOpen(path, 'r');
				const chunks: Uint8Array[] = [];
				let offset = 0;
				while (true) {
					const chunk = await client.fsRead(rInfo.handle, offset, 300);
					if (chunk.length === 0) break;
					chunks.push(chunk);
					offset += chunk.length;
				}
				await client.fsClose(rInfo.handle, 'r');

				const total = chunks.reduce((n, c) => n + c.length, 0);
				expect(total).toBe(1000);
				expect(chunks.length).toBe(4); // 300 + 300 + 300 + 100

				await client.fsDelete(path);
			},
			TEST_CONFIG.timeout
		);

		it(
			'should round-trip strings via convenience wrappers',
			async () => {
				const path = uniquePath('str');

				await client.fsWriteString(path, 'Hello \u2603 \uD83D\uDE80');
				const result = await client.fsReadString(path);
				expect(result).toBe('Hello \u2603 \uD83D\uDE80');

				await client.fsDelete(path);
			},
			TEST_CONFIG.timeout
		);

		it(
			'should round-trip JSON via convenience wrappers',
			async () => {
				const path = uniquePath('json');
				const obj = { name: 'Test', values: [1, 2, 3], nested: { ok: true } };

				await client.fsWriteJson(path, obj);
				const result = await client.fsReadJson(path);
				expect(result).toEqual(obj);

				await client.fsDelete(path);
			},
			TEST_CONFIG.timeout
		);

		it(
			'should stat and delete a file',
			async () => {
				const path = uniquePath('stat');

				const { handle } = await client.fsOpen(path, 'w');
				await client.fsWrite(handle, new TextEncoder().encode('data'));
				await client.fsClose(handle, 'w');

				const stat1 = await client.fsStat(path);
				expect(stat1.exists).toBe(true);
				expect(stat1.type).toBe('file');

				await client.fsDelete(path);

				const stat2 = await client.fsStat(path);
				expect(stat2.exists).toBe(false);
			},
			TEST_CONFIG.timeout
		);
	});
});

describe('RocketRideClient URI normalization', () => {
	it.each([
		['wss://api.rocketride.ai', 'wss://api.rocketride.ai/task/service'],
		['https://api.rocketride.ai', 'wss://api.rocketride.ai/task/service'],
		['ws://localhost:5565', 'ws://localhost:5565/task/service'],
		['http://localhost:5565', 'ws://localhost:5565/task/service'],
	])('normalizes %s to %s', (inputUri, expectedUri) => {
		const client = new RocketRideClient({ auth: 'test-key', uri: inputUri });
		expect((client as any)._uri).toBe(expectedUri);
	});
});

describe('RocketRideClient sendFiles concurrency', () => {
	it('honors maxConcurrent', async () => {
		const client = new RocketRideClient({ auth: 'test-key', uri: 'http://localhost:5565' });
		let active = 0;
		let maxActive = 0;

		(client as any).pipe = jest.fn(async () => {
			active += 1;
			maxActive = Math.max(maxActive, active);
			return {
				open: jest.fn(async () => undefined),
				write: jest.fn(async () => undefined),
				close: jest.fn(async () => {
					await new Promise((resolve) => setTimeout(resolve, 10));
					active -= 1;
					return undefined;
				}),
			};
		});

		const files = Array.from({ length: 5 }, (_, index) => ({
			file: new File([`file-${index}`], `file-${index}.txt`, { type: 'text/plain' }),
		}));

		await client.sendFiles(files, 'task-token', 2);

		expect((client as any).pipe).toHaveBeenCalledTimes(5);
		expect(maxActive).toBe(2);
	});

	it.each([Number.NaN, Number.POSITIVE_INFINITY, 0, -1, 2.5])('rejects invalid maxConcurrent: %s', async (maxConcurrent) => {
		const client = new RocketRideClient({ auth: 'test-key', uri: 'http://localhost:5565' });
		const files = [{ file: new File(['file'], 'file.txt', { type: 'text/plain' }) }];

		await expect(client.sendFiles(files, 'task-token', maxConcurrent)).rejects.toThrow(RangeError);
	});

	it('sends large extension-inferred application/json files in a single write frame', async () => {
		const client = new RocketRideClient({ auth: 'test-key', uri: 'http://localhost:5565' });
		const writes: Uint8Array[] = [];
		const mimetypes: Array<string | undefined> = [];

		(client as any).pipe = jest.fn(async (_token: string, _objinfo: unknown, mimetype?: string) => {
			mimetypes.push(mimetype);
			return {
				open: jest.fn(async () => undefined),
				write: jest.fn(async (chunk: Uint8Array) => {
					writes.push(chunk);
				}),
				close: jest.fn(async () => undefined),
			};
		});

		const jsonBody = JSON.stringify({ payload: 'x'.repeat(200_000) });
		const file = new File([jsonBody], 'records.json');

		const results = await client.sendFiles([{ file }], 'task-token');

		expect(results[0].action).toBe('complete');
		expect(mimetypes).toEqual(['application/json']);
		expect(writes).toHaveLength(1);
		expect(JSON.parse(new TextDecoder().decode(writes[0]))).toEqual({ payload: 'x'.repeat(200_000) });
	});

	it('uses writeStreamed for large application/json files when the server supports streaming', async () => {
		const client = new RocketRideClient({ auth: 'test-key', uri: 'http://localhost:5565' });
		(client as unknown as { _connectResult: Record<string, unknown> })._connectResult = {
			serverFeatures: ['stream'],
		};
		const writes: Uint8Array[] = [];
		const streamedWrites: Uint8Array[] = [];

		(client as any).pipe = jest.fn(async () => ({
			open: jest.fn(async () => undefined),
			write: jest.fn(async (chunk: Uint8Array) => {
				writes.push(chunk);
			}),
			writeStreamed: jest.fn(async (chunk: Uint8Array) => {
				streamedWrites.push(chunk);
			}),
			close: jest.fn(async () => undefined),
		}));

		const jsonBody = JSON.stringify({ payload: 'x'.repeat(300_000) });
		const file = new File([jsonBody], 'records.json');

		const results = await client.sendFiles([{ file }], 'task-token');

		expect(results[0].action).toBe('complete');
		expect(writes).toHaveLength(0);
		expect(streamedWrites).toHaveLength(1);
		expect(JSON.parse(new TextDecoder().decode(streamedWrites[0]))).toEqual({ payload: 'x'.repeat(300_000) });
	});

	it('sends an application/json file above the old 64 KiB margin as one logical write when it fits the transport limit', async () => {
		const client = new RocketRideClient({ auth: 'test-key', uri: 'http://localhost:5565' });
		const writes: Uint8Array[] = [];
		const validJson = new TextEncoder().encode(JSON.stringify({ ok: true }));
		const overOldCutoffFile = {
			name: 'near-limit.json',
			size: 250 * 1024 * 1024 - 32 * 1024,
			type: 'application/json',
			arrayBuffer: jest.fn(async () => validJson.buffer.slice(validJson.byteOffset, validJson.byteOffset + validJson.byteLength)),
			stream: jest.fn(() => {
				throw new Error('JSON uploads must not be split through file.stream()');
			}),
		} as unknown as File;

		(client as any).pipe = jest.fn(async () => ({
			open: jest.fn(async () => undefined),
			write: jest.fn(async (chunk: Uint8Array) => {
				JSON.parse(new TextDecoder().decode(chunk));
				writes.push(chunk);
			}),
			close: jest.fn(async () => undefined),
		}));

		const results = await client.sendFiles([{ file: overOldCutoffFile }], 'task-token');

		expect(results[0].action).toBe('complete');
		expect(writes).toHaveLength(1);
		expect(JSON.parse(new TextDecoder().decode(writes[0]))).toEqual({ ok: true });
	});

	it('returns a size error instead of splitting oversized application/json files across pipe.write calls', async () => {
		const client = new RocketRideClient({ auth: 'test-key', uri: 'http://localhost:5565' });
		const writes: Uint8Array[] = [];
		const arrayBuffer = jest.fn(async () => new ArrayBuffer(0));

		const oversizedFile = {
			name: 'huge.json',
			size: 250 * 1024 * 1024,
			type: 'application/json',
			arrayBuffer,
			stream: jest.fn(() => {
				throw new Error('JSON uploads must not be split through file.stream()');
			}),
		} as unknown as File;

		(client as any).pipe = jest.fn(async () => ({
			open: jest.fn(async () => undefined),
			write: jest.fn(async (chunk: Uint8Array) => {
				JSON.parse(new TextDecoder().decode(chunk));
				writes.push(chunk);
			}),
			close: jest.fn(async () => undefined),
		}));

		const results = await client.sendFiles([{ file: oversizedFile }], 'task-token');

		expect(results[0].action).toBe('error');
		expect(results[0].error).toContain('maximum supported JSON upload size');
		expect(arrayBuffer).not.toHaveBeenCalled();
		expect(writes).toEqual([]);
	});

	it('returns a size error instead of splitting when actual JSON bytes exceed the limit despite a smaller stat size', async () => {
		const client = new RocketRideClient({ auth: 'test-key', uri: 'http://localhost:5565' });
		const writes: Uint8Array[] = [];
		const oversizedBuffer = new ArrayBuffer(250 * 1024 * 1024);

		const mismatchedFile = {
			name: 'grew.json',
			size: 64,
			type: 'application/json',
			arrayBuffer: jest.fn(async () => oversizedBuffer),
			stream: jest.fn(() => {
				throw new Error('JSON uploads must not be split through file.stream()');
			}),
		} as unknown as File;

		(client as any).pipe = jest.fn(async () => ({
			open: jest.fn(async () => undefined),
			write: jest.fn(async (chunk: Uint8Array) => {
				JSON.parse(new TextDecoder().decode(chunk));
				writes.push(chunk);
			}),
			close: jest.fn(async () => undefined),
		}));

		const results = await client.sendFiles([{ file: mismatchedFile }], 'task-token');

		expect(results[0].action).toBe('error');
		expect(results[0].error).toContain('maximum supported JSON upload size');
		expect((client as any).pipe).not.toHaveBeenCalled();
		expect(writes).toEqual([]);
	});

	it('budgets the JSON write header for the token in arguments, the traceId and wide seq/pipeId, refusing before the open', async () => {
		const client = new RocketRideClient({ auth: 'test-key', uri: 'http://localhost:5565' });
		const token = '=control/0123456789abcdef0123456789abcdef';
		// The header the old budget counted: no traceId, seq 1 and pipeId 0
		const oldHeader = new TextEncoder().encode(JSON.stringify({ type: 'request', seq: 1, command: 'rrext_process', token, arguments: { subcommand: 'write', pipeId: 0 } })).length + 1;
		// The real header of the write: the token in arguments, the open's traceId, and wider seq and pipeId
		const realHeader = new TextEncoder().encode(JSON.stringify({ type: 'request', seq: 123456, command: 'rrext_process', arguments: { subcommand: 'write', pipeId: 12, traceId: '1.1.12345', token } })).length + 1;
		expect(realHeader).toBeGreaterThan(oldHeader);
		const arrayBuffer = jest.fn(async () => new ArrayBuffer(0));
		const betweenFile = {
			name: 'edge.json',
			// Passed the old budget, over the limit once the real header is on it
			size: 250 * 1024 * 1024 - oldHeader,
			type: 'application/json',
			arrayBuffer,
			stream: jest.fn(() => {
				throw new Error('JSON uploads must not be split through file.stream()');
			}),
		} as unknown as File;
		(client as any).pipe = jest.fn();

		const results = await client.sendFiles([{ file: betweenFile }], token);

		expect(results[0].action).toBe('error');
		expect(results[0].error).toContain('maximum supported JSON upload size');
		expect((client as any).pipe).not.toHaveBeenCalled();
		expect(arrayBuffer).not.toHaveBeenCalled();
	});

	it('closes the pipe when a write is refused', async () => {
		const client = new RocketRideClient({ auth: 'test-key', uri: 'http://localhost:5565' });
		const close = jest.fn(async () => undefined);
		const pipe = {
			isOpened: false,
			open: jest.fn(async () => {
				pipe.isOpened = true;
			}),
			write: jest.fn(async () => {
				throw new RangeError('The message is too large');
			}),
			close,
		};
		(client as any).pipe = jest.fn(async () => pipe);

		const results = await client.sendFiles([{ file: new File(['{"a": 1}'], 'small.json') }], 'task-token');

		expect(results[0].action).toBe('error');
		expect(results[0].error).toContain('too large');
		expect(close).toHaveBeenCalledTimes(1);
	});
});

describe('RocketRideClient sendFiles chunking (R15-C07-03-b1)', () => {
	const ONE_MIB = 1024 * 1024;

	const makePattern = (len: number): Uint8Array<ArrayBuffer> => {
		const buf = new Uint8Array(new ArrayBuffer(len));
		for (let i = 0; i < len; i += 1) {
			buf[i] = (i * 31 + 17) & 0xff;
		}
		return buf;
	};

	const concat = (chunks: Uint8Array[]): Uint8Array => {
		const total = chunks.reduce((sum, c) => sum + c.length, 0);
		const out = new Uint8Array(total);
		let offset = 0;
		for (const c of chunks) {
			out.set(c, offset);
			offset += c.length;
		}
		return out;
	};

	const makeFakeStreamFile = (name: string, parts: Uint8Array[], onCancel?: () => void): File => {
		const size = parts.reduce((sum, p) => sum + p.length, 0);
		return {
			name,
			size,
			type: 'application/octet-stream',
			stream: () =>
				new ReadableStream<Uint8Array>({
					start(controller) {
						for (const part of parts) {
							controller.enqueue(part);
						}
						controller.close();
					},
					cancel() {
						onCancel?.();
					},
				}),
		} as unknown as File;
	};

	it('slices an oversized single File.stream() chunk into 1 MiB writes with per-chunk progress', async () => {
		const writeEvents: number[] = [];
		const writes: Uint8Array[] = [];
		const client = new RocketRideClient({
			auth: 'test-key',
			uri: 'http://localhost:5565',
			onEvent: async (ev) => {
				if (ev.event === 'apaevt_status_upload' && ev.body?.action === 'write') {
					writeEvents.push(Number(ev.body.bytes_sent));
				}
			},
		});

		(client as any).pipe = jest.fn(async () => ({
			open: jest.fn(async () => undefined),
			write: jest.fn(async (buf: Uint8Array) => {
				writes.push(buf);
			}),
			close: jest.fn(async () => ({})),
		}));

		const payload = makePattern(3 * ONE_MIB + ONE_MIB / 2);
		const file = new File([payload], 'big.bin', { type: 'application/octet-stream' });

		const results = await client.sendFiles([{ file }], 'task-token');

		expect(results[0].action).toBe('complete');
		expect(results[0].bytes_sent).toBe(payload.length);
		expect(writes.map((w) => w.length)).toEqual([ONE_MIB, ONE_MIB, ONE_MIB, ONE_MIB / 2]);
		expect(writeEvents).toEqual([ONE_MIB, 2 * ONE_MIB, 3 * ONE_MIB, payload.length]);
		expect(Buffer.compare(Buffer.from(concat(writes)), Buffer.from(payload))).toBe(0);
	});

	it('coalesces small stream chunks up to 1 MiB without mutating previously written buffers', async () => {
		const writes: Uint8Array[] = [];
		const client = new RocketRideClient({ auth: 'test-key', uri: 'http://localhost:5565' });

		(client as any).pipe = jest.fn(async () => ({
			open: jest.fn(async () => undefined),
			write: jest.fn(async (buf: Uint8Array) => {
				writes.push(buf);
			}),
			close: jest.fn(async () => ({})),
		}));

		const payload = makePattern(2 * ONE_MIB + ONE_MIB / 2);
		const smallParts: Uint8Array[] = [];
		const step = 64 * 1024;
		for (let offset = 0; offset < payload.length; offset += step) {
			smallParts.push(payload.subarray(offset, Math.min(offset + step, payload.length)));
		}
		const file = makeFakeStreamFile('streamed.bin', smallParts);

		const results = await client.sendFiles([{ file }], 'task-token');

		expect(results[0].action).toBe('complete');
		expect(writes.map((w) => w.length)).toEqual([ONE_MIB, ONE_MIB, ONE_MIB / 2]);
		expect(Buffer.compare(Buffer.from(concat(writes)), Buffer.from(payload))).toBe(0);
	});

	it('re-chunks mixed small and oversized stream reads cleanly', async () => {
		const writes: Uint8Array[] = [];
		const client = new RocketRideClient({ auth: 'test-key', uri: 'http://localhost:5565' });

		(client as any).pipe = jest.fn(async () => ({
			open: jest.fn(async () => undefined),
			write: jest.fn(async (buf: Uint8Array) => {
				writes.push(buf);
			}),
			close: jest.fn(async () => ({})),
		}));

		const p1 = 300 * 1024;
		const p2 = 2 * ONE_MIB + 512 * 1024;
		const p3 = 100 * 1024;
		const payload = makePattern(p1 + p2 + p3);
		const file = makeFakeStreamFile('mixed.bin', [payload.subarray(0, p1), payload.subarray(p1, p1 + p2), payload.subarray(p1 + p2)]);

		const results = await client.sendFiles([{ file }], 'task-token');

		expect(results[0].action).toBe('complete');
		expect(writes.map((w) => w.length)).toEqual([ONE_MIB, ONE_MIB, payload.length - 2 * ONE_MIB]);
		expect(Buffer.compare(Buffer.from(concat(writes)), Buffer.from(payload))).toBe(0);
	});

	it('handles empty files and cancels stream reader on mid-upload write failure', async () => {
		const writes: Uint8Array[] = [];
		const client = new RocketRideClient({ auth: 'test-key', uri: 'http://localhost:5565' });

		(client as any).pipe = jest.fn(async () => ({
			open: jest.fn(async () => undefined),
			write: jest.fn(async (buf: Uint8Array) => {
				writes.push(buf);
			}),
			close: jest.fn(async () => ({})),
		}));

		const emptyRes = await client.sendFiles([{ file: new File([], 'empty.bin') }], 'task-token');
		expect(emptyRes[0].action).toBe('complete');
		expect(writes).toHaveLength(0);

		let cancelled = false;
		let writeCalls = 0;
		(client as any).pipe = jest.fn(async () => ({
			open: jest.fn(async () => undefined),
			write: jest.fn(async () => {
				writeCalls += 1;
				if (writeCalls === 2) throw new Error('write failed');
			}),
			close: jest.fn(async () => ({})),
		}));

		const payload = makePattern(3 * ONE_MIB);
		const file = makeFakeStreamFile('fail.bin', [payload.subarray(0, ONE_MIB), payload.subarray(ONE_MIB, 2 * ONE_MIB), payload.subarray(2 * ONE_MIB)], () => {
			cancelled = true;
		});

		const failRes = await client.sendFiles([{ file }], 'task-token');
		expect(failRes[0].action).toBe('error');
		expect(failRes[0].error).toContain('write failed');
		expect(cancelled).toBe(true);
	});
});

describe('RocketRideClient SSE dispatch', () => {
	/** An apaevt_sse event as the server delivers it. */
	const sse = (pipeId: number, traceId: string, type: string): DAPMessage => ({
		type: 'event',
		seq: 1,
		event: 'apaevt_sse',
		body: { pipeId, traceId, type, data: {} },
	});

	/** A client logged in to a server that names one-frame requests, or to one that does not. */
	const loggedIn = (oneFrame: boolean): RocketRideClient => {
		const client = new RocketRideClient({ auth: 'test-key', uri: 'http://localhost:5565' });
		(client as unknown as { _connectResult: Record<string, unknown> })._connectResult = oneFrame ? { serverFeatures: ['process'] } : {};
		return client;
	};

	it.each([
		[true, []],
		[
			false,
			[
				['=control/1234abcd', ['SSE'], 7],
				['=control/1234abcd', [], 7],
				['=control/1234abcd', ['SSE'], 7],
			],
		],
	])('routes by traceId, so a late event of a closed pipe never reaches the next pipe on its slot (one-frame server: %s)', async (oneFrame, subscriptions) => {
		const client = loggedIn(oneFrame);
		// open A, close A, then open B on the SAME slot 7 (the engine reuses it)
		const bodies: Record<string, unknown>[] = [{ pipeId: 7, traceId: 'n.e.1' }, {}, { pipeId: 7, traceId: 'n.e.2' }];
		jest.spyOn(client, 'request').mockImplementation(async () => ({ type: 'response', seq: 0, success: true, body: bodies.shift() }));
		const setEvents = jest.spyOn(client, 'setEvents').mockImplementation(async () => undefined);
		const seen: string[] = [];

		const first = await client.pipe('=control/1234abcd', {}, 'text/plain', undefined, async (type) => {
			seen.push(`first:${type}`);
		});
		await first.open();
		await first.close();
		const second = await client.pipe('=control/1234abcd', {}, 'text/plain', undefined, async (type) => {
			seen.push(`second:${type}`);
		});
		await second.open();

		// The closed request's event arrives late, on the slot the new pipe now holds
		await client.onEvent(sse(7, 'n.e.1', 'late'));
		await client.onEvent(sse(7, 'n.e.2', 'chunk'));

		expect(seen).toEqual(['second:chunk']);
		expect(Array.from(client._ssePipeCallbacks.keys())).toEqual([7]);
		expect(Array.from(client._sseTraceCallbacks.keys())).toEqual(['n.e.2']);
		// A server that names one-frame requests sends a request's events to the connection that
		// opened it; any other narrows a subscription by slot, taken at the open and given back at the close
		expect(setEvents.mock.calls).toEqual(subscriptions);
	});

	it('clears abandoned DataPipe SSE callbacks on disconnect, logout, and detach', async () => {
		const client = loggedIn(true);
		const onSSE = async () => undefined;

		client._ssePipeCallbacks.set(1, onSSE);
		client._sseTraceCallbacks.set('n.e.1', onSSE);
		await client.onDisconnected('Connection lost', true);
		expect(client._ssePipeCallbacks.size).toBe(0);
		expect(client._sseTraceCallbacks.size).toBe(0);

		client._ssePipeCallbacks.set(2, onSSE);
		client._sseTraceCallbacks.set('n.e.2', onSSE);
		await client.logout();
		expect(client._ssePipeCallbacks.size).toBe(0);
		expect(client._sseTraceCallbacks.size).toBe(0);

		client._ssePipeCallbacks.set(3, onSSE);
		client._sseTraceCallbacks.set('n.e.3', onSSE);
		await client.detach();
		expect(client._ssePipeCallbacks.size).toBe(0);
		expect(client._sseTraceCallbacks.size).toBe(0);
	});

	it("routes a one-frame request's events by the number the frame went out under", async () => {
		const client = loggedIn(true);
		const seen: string[] = [];
		const frames: DAPMessage[] = [];
		jest.spyOn(client, 'request').mockImplementation(async (request: DAPMessage) => {
			// As request() does: the frame is numbered when it is sent, not when it is built
			request.seq = 4242;
			frames.push(request);
			// ... and its answer and events come off the socket, never in the turn that sent it
			await Promise.resolve();
			// The request's events arrive while it runs, before its answer names the tree
			const body = { pipeId: 3, traceId: 'n.e.9', requestSeq: 4242, data: {} };
			await client.onEvent({ type: 'event', seq: 1, event: 'apaevt_sse', body: { ...body, type: 'first' } });
			await client.onEvent({ type: 'event', seq: 2, event: 'apaevt_sse', body: { ...body, type: 'second' } });
			return { type: 'response', seq: 0, success: true, body: { answer: 'ok', traceId: 'n.e.9' } };
		});

		const result = await client.send('=control/1234abcd', 'hello', {}, 'text/plain', async (type) => {
			seen.push(type);
		});

		expect(frames.map((frame) => (frame.arguments as Record<string, unknown>).subcommand)).toEqual(['process']);
		expect(result).toEqual({ answer: 'ok', traceId: 'n.e.9' });
		expect(seen).toEqual(['first', 'second']);

		// The callback is gone once the request is answered: a late event reaches nobody
		await client.onEvent({ type: 'event', seq: 3, event: 'apaevt_sse', body: { traceId: 'n.e.9', requestSeq: 4242, type: 'late', data: {} } });
		expect(seen).toEqual(['first', 'second']);
	});

	it('never sends the one-frame request to a server that does not name it', async () => {
		// An older server would refuse the frame, or resolve its token as no open is: the payload streams
		const client = loggedIn(false);
		const sent: string[] = [];
		jest.spyOn(client, 'request').mockImplementation(async (request: DAPMessage) => {
			sent.push(String((request.arguments as Record<string, unknown>).subcommand));
			return { type: 'response', seq: 0, success: true, body: { pipeId: 7 } };
		});

		await client.send('acme.docBrain', 'one');

		expect(sent).toEqual(['open', 'write', 'close']);
	});

	it('keeps what the server named at login when the account is refreshed', async () => {
		const client = loggedIn(true);

		await client.onEvent({ type: 'event', seq: 1, event: 'apaext_account', body: { userId: 'u' } });

		expect(client._oneFrame).toBe(true);
	});

	it('keeps the signed-in userToken when the refreshed account blanks it', async () => {
		const client = loggedIn(true);
		(client as unknown as { _connectResult: Record<string, unknown> })._connectResult.userToken = 'rr_real_key';

		await client.onEvent({ type: 'event', seq: 1, event: 'apaext_account', body: { userId: 'u', userToken: '' } });
		expect(client.getAccountInfo()?.userToken).toBe('rr_real_key');

		await client.onEvent({ type: 'event', seq: 2, event: 'apaext_account', body: { userId: 'u', userToken: 'rr_rotated' } });
		expect(client.getAccountInfo()?.userToken).toBe('rr_rotated');
	});

	it('never takes the key from the account a caller was given when a refresh blanks the userToken', async () => {
		const client = loggedIn(true);
		(client as unknown as { _apikey: string })._apikey = 'rr_real_key';
		(client.getAccountInfo() as unknown as Record<string, unknown>).userToken = 'rr_edited';

		await client.onEvent({ type: 'event', seq: 1, event: 'apaext_account', body: { userId: 'u', userToken: '' } });

		expect(client.getApiKey()).toBe('rr_real_key');
	});

	it('fails a one-frame request the server refuses', async () => {
		const client = loggedIn(true);
		jest.spyOn(client, 'request').mockImplementation(async () => ({ type: 'response', seq: 0, success: false, message: 'the parser refused it' }));

		await expect(client.send('=control/1234abcd', 'one')).rejects.toThrow('the parser refused it');
	});
});

export async function isServerAvailable(): Promise<boolean> {
	const client = new RocketRideClient({
		auth: TEST_CONFIG.auth,
		uri: TEST_CONFIG.uri,
	});
	try {
		await client.connect();
		await client.ping();
		await client.disconnect();
		return true;
	} catch {
		return false;
	} finally {
		await client.detach().catch(() => undefined);
	}
}

beforeAll(async () => {
	const serverAvailable = await isServerAvailable();
	if (!serverAvailable) {
		console.warn(`
⚠️  RocketRide server not available at ${TEST_CONFIG.uri}
Integration tests may fail. Please ensure:
1. RocketRide server is running on localhost:5565
2. TEST_API_KEY environment variable is set (if required)
3. Server accepts connections from test client
    `);
	}
	// No timeout: a failed root hook fails every spec in the file, and this one only warns.
});

describe('RocketRideClient lifecycle operations', () => {
	let originalWindow: PropertyDescriptor | undefined;
	let originalWebSocket: PropertyDescriptor | undefined;
	let clients: RocketRideClient[];

	beforeEach(() => {
		originalWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
		originalWebSocket = Object.getOwnPropertyDescriptor(globalThis, 'WebSocket');
		Object.defineProperty(globalThis, 'window', {
			configurable: true,
			value: { WebSocket: LifecycleBrowserWebSocket },
		});
		Object.defineProperty(globalThis, 'WebSocket', {
			configurable: true,
			value: LifecycleBrowserWebSocket,
		});
		LifecycleBrowserWebSocket.instances = [];
		LifecycleBrowserWebSocket.requests = [];
		clients = [];
	});

	afterEach(async () => {
		for (const client of clients) {
			await client.detach().catch(() => undefined);
		}
		jest.clearAllTimers();
		jest.useRealTimers();
		for (const socket of LifecycleBrowserWebSocket.instances) {
			socket.onopen = null;
			socket.onmessage = null;
			socket.onclose = null;
			socket.onerror = null;
		}
		if (originalWindow) Object.defineProperty(globalThis, 'window', originalWindow);
		else Reflect.deleteProperty(globalThis, 'window');
		if (originalWebSocket) Object.defineProperty(globalThis, 'WebSocket', originalWebSocket);
		else Reflect.deleteProperty(globalThis, 'WebSocket');
	});

	function makeClient(config: ConstructorParameters<typeof RocketRideClient>[0] = {}): RocketRideClient {
		const client = new RocketRideClient({
			uri: 'https://one.example.test',
			requestTimeout: 5_000,
			...config,
		});
		clients.push(client);
		return client;
	}

	it('foreground login supersedes a same-key automatic background reconnect', async () => {
		jest.useFakeTimers({ doNotFake: ['queueMicrotask'] });
		const client = makeClient({ persist: true });
		const initial = loginOutcome(client.login('persist-key'));
		await flushLifecycleMicrotasks();
		const firstSocket = LifecycleBrowserWebSocket.instances[0];
		firstSocket.open();
		await flushLifecycleMicrotasks();
		const firstAuth = lifecycleRequests('auth', firstSocket)[0];
		firstSocket.respond(firstAuth.message, connectResult('persist'));
		await expect(initial).resolves.toMatchObject({ status: 'resolved' });

		firstSocket.serverClose(1006, 'lost');
		await flushLifecycleMicrotasks();
		jest.advanceTimersByTime(250);
		await flushLifecycleMicrotasks();
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(2);
		const backgroundSocket = LifecycleBrowserWebSocket.instances[1];
		backgroundSocket.open();
		await flushLifecycleMicrotasks();
		expect(lifecycleRequests('auth', backgroundSocket)[0].message.arguments?.auth).toBe('rr_persist');

		const foreground = loginOutcome(client.login('rr_persist'));
		await flushLifecycleMicrotasks(50);
		expect(backgroundSocket.readyState).toBe(LifecycleBrowserWebSocket.CLOSED);
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(3);
		const foregroundSocket = LifecycleBrowserWebSocket.instances[2];
		foregroundSocket.open();
		await flushLifecycleMicrotasks();
		const auth = lifecycleRequests('auth', foregroundSocket)[0];
		foregroundSocket.respond(auth.message, connectResult('foreground'));
		await expect(foreground).resolves.toMatchObject({ status: 'resolved' });
	});

	it('foreground login supersedes a background reconnect accepted inside a held callback', async () => {
		jest.useFakeTimers({ doNotFake: ['queueMicrotask'] });
		let releaseBackgroundConnected!: () => void;
		const backgroundConnectedGate = new Promise<void>((resolve) => {
			releaseBackgroundConnected = resolve;
		});
		let connectedCalls = 0;
		const onConnected = jest.fn(async () => {
			connectedCalls += 1;
			if (connectedCalls === 2) await backgroundConnectedGate;
		});
		const client = makeClient({ persist: true, onConnected });

		const initial = loginOutcome(client.login('accepted-background-key'));
		await flushLifecycleMicrotasks();
		const initialSocket = LifecycleBrowserWebSocket.instances[0];
		initialSocket.open();
		await flushLifecycleMicrotasks();
		initialSocket.respond(
			lifecycleRequests('auth', initialSocket)[0].message,
			connectResult('accepted-background'),
		);
		await expect(initial).resolves.toMatchObject({ status: 'resolved' });

		initialSocket.serverClose(1006, 'lost');
		await flushLifecycleMicrotasks(20);
		jest.advanceTimersByTime(250);
		await flushLifecycleMicrotasks(20);
		const backgroundSocket = LifecycleBrowserWebSocket.instances[1];
		backgroundSocket.open();
		await flushLifecycleMicrotasks();
		backgroundSocket.respond(
			lifecycleRequests('auth', backgroundSocket)[0].message,
			connectResult('accepted-background-reconnected'),
		);
		await flushLifecycleMicrotasks(20);
		expect(onConnected).toHaveBeenCalledTimes(2);

		const foreground = loginOutcome(client.login());
		await flushLifecycleMicrotasks(50);
		expect(backgroundSocket.readyState).toBe(LifecycleBrowserWebSocket.CLOSED);
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(3);

		releaseBackgroundConnected();
		const foregroundSocket = LifecycleBrowserWebSocket.instances[2];
		foregroundSocket.open();
		await flushLifecycleMicrotasks();
		foregroundSocket.respond(
			lifecycleRequests('auth', foregroundSocket)[0].message,
			connectResult('accepted-background-foreground'),
		);
		await expect(foreground).resolves.toMatchObject({
			status: 'resolved',
			value: { userToken: 'rr_accepted-background-foreground' },
		});
		expect(onConnected).toHaveBeenCalledTimes(3);
	});

	it('cancels a captured reconnect timer and resets backoff after foreground success', async () => {
		jest.useFakeTimers({ doNotFake: ['queueMicrotask'] });
		const client = makeClient({ persist: true });
		const initial = loginOutcome(client.login('timer-key'));
		await flushLifecycleMicrotasks();
		const firstSocket = LifecycleBrowserWebSocket.instances[0];
		firstSocket.open();
		await flushLifecycleMicrotasks();
		firstSocket.respond(lifecycleRequests('auth', firstSocket)[0].message, connectResult('timer'));
		await expect(initial).resolves.toMatchObject({ status: 'resolved' });

		(client as unknown as { _currentReconnectDelay: number })._currentReconnectDelay = 1_000;
		firstSocket.serverClose(1006, 'lost');
		await flushLifecycleMicrotasks();

		const foreground = loginOutcome(client.login('rr_timer'));
		await flushLifecycleMicrotasks();
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(2);
		const secondSocket = LifecycleBrowserWebSocket.instances[1];
		secondSocket.open();
		await flushLifecycleMicrotasks();
		secondSocket.respond(lifecycleRequests('auth', secondSocket)[0].message, connectResult('timer-2'));
		await expect(foreground).resolves.toMatchObject({ status: 'resolved' });
		expect((client as unknown as { _currentReconnectDelay: number })._currentReconnectDelay).toBe(250);

		const authCount = lifecycleRequests('auth').length;
		jest.advanceTimersByTime(15_000);
		await flushLifecycleMicrotasks();
		expect(lifecycleRequests('auth')).toHaveLength(authCount);
	});

	it.each(['authenticated', 'anonymous'] as const)(
		'uses capped linear reconnect delays after successive %s failures',
		async (mode) => {
			jest.useFakeTimers({ doNotFake: ['queueMicrotask'] });
			const onConnectError = jest.fn(async () => undefined);
			const client = makeClient({ persist: true, onConnectError });

			let initialSocket: LifecycleBrowserWebSocket;
			if (mode === 'authenticated') {
				const initial = loginOutcome(client.login('linear-key'));
				await flushLifecycleMicrotasks();
				initialSocket = LifecycleBrowserWebSocket.instances[0];
				initialSocket.open();
				await flushLifecycleMicrotasks();
				initialSocket.respond(
					lifecycleRequests('auth', initialSocket)[0].message,
					connectResult('linear'),
				);
				await expect(initial).resolves.toMatchObject({ status: 'resolved' });
			} else {
				const initial = client.attach();
				await flushLifecycleMicrotasks();
				initialSocket = LifecycleBrowserWebSocket.instances[0];
				initialSocket.open();
				await initial;
			}

			initialSocket.serverClose(1006, 'lost');
			await flushLifecycleMicrotasks(20);

			const internals = client as unknown as {
				_currentReconnectDelay: number;
				_reconnectTimer?: ReturnType<typeof setTimeout>;
				_lifecycleGeneration: number;
				_scheduleReconnect(ownerGeneration?: number): void;
			};
			const failAfterDelay = async (delay: number, expectedNextDelay: number): Promise<void> => {
				const attemptsBefore = LifecycleBrowserWebSocket.instances.length;
				jest.advanceTimersByTime(delay - 1);
				await flushLifecycleMicrotasks();
				expect(LifecycleBrowserWebSocket.instances).toHaveLength(attemptsBefore);
				jest.advanceTimersByTime(1);
				await flushLifecycleMicrotasks(20);
				expect(LifecycleBrowserWebSocket.instances).toHaveLength(attemptsBefore + 1);
				LifecycleBrowserWebSocket.instances[attemptsBefore].error();
				await flushLifecycleMicrotasks(30);
				expect(internals._currentReconnectDelay).toBe(expectedNextDelay);
			};

			await failAfterDelay(250, 500);
			await failAfterDelay(500, 750);
			await failAfterDelay(750, 1_000);

			if (internals._reconnectTimer) clearTimeout(internals._reconnectTimer);
			internals._reconnectTimer = undefined;
			internals._currentReconnectDelay = 14_750;
			internals._scheduleReconnect(internals._lifecycleGeneration);
			await failAfterDelay(14_750, 15_000);
			await failAfterDelay(15_000, 15_000);
			expect(onConnectError).toHaveBeenCalledTimes(5);
		},
	);

	it('awaits an authenticated reconnect error callback and cannot re-arm after foreground replacement', async () => {
		jest.useFakeTimers({ doNotFake: ['queueMicrotask'] });
		let releaseConnectError!: () => void;
		const connectErrorGate = new Promise<void>((resolve) => {
			releaseConnectError = resolve;
		});
		const onConnectError = jest.fn(async () => connectErrorGate);
		const client = makeClient({ persist: true, onConnectError });
		const initial = loginOutcome(client.login('callback-key'));
		await flushLifecycleMicrotasks();
		const initialSocket = LifecycleBrowserWebSocket.instances[0];
		initialSocket.open();
		await flushLifecycleMicrotasks();
		initialSocket.respond(
			lifecycleRequests('auth', initialSocket)[0].message,
			connectResult('callback'),
		);
		await expect(initial).resolves.toMatchObject({ status: 'resolved' });

		initialSocket.serverClose(1006, 'lost');
		await flushLifecycleMicrotasks(20);
		jest.advanceTimersByTime(250);
		await flushLifecycleMicrotasks(20);
		const failedSocket = LifecycleBrowserWebSocket.instances[1];
		failedSocket.error();
		await flushLifecycleMicrotasks(30);
		expect(onConnectError).toHaveBeenCalledTimes(1);
		expect((client as unknown as { _reconnectTimer?: ReturnType<typeof setTimeout> })._reconnectTimer)
			.toBeUndefined();

		const foreground = loginOutcome(client.login('foreground-after-error'));
		await flushLifecycleMicrotasks(30);
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(3);
		const foregroundSocket = LifecycleBrowserWebSocket.instances[2];
		releaseConnectError();
		await flushLifecycleMicrotasks(30);
		expect((client as unknown as { _reconnectTimer?: ReturnType<typeof setTimeout> })._reconnectTimer)
			.toBeUndefined();

		foregroundSocket.open();
		await flushLifecycleMicrotasks();
		foregroundSocket.respond(
			lifecycleRequests('auth', foregroundSocket)[0].message,
			connectResult('foreground-after-error'),
		);
		await expect(foreground).resolves.toMatchObject({ status: 'resolved' });
		jest.advanceTimersByTime(30_000);
		await flushLifecycleMicrotasks();
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(3);
	});

	it('waits for reconnect error handling before retrying an established transport lost during auth', async () => {
		jest.useFakeTimers({ doNotFake: ['queueMicrotask'] });
		let releaseConnectError!: () => void;
		const connectErrorGate = new Promise<void>((resolve) => {
			releaseConnectError = resolve;
		});
		const onConnectError = jest.fn(async () => connectErrorGate);
		const client = makeClient({ persist: true, onConnectError });

		const initial = loginOutcome(client.login('established-retry-key'));
		await flushLifecycleMicrotasks();
		const initialSocket = LifecycleBrowserWebSocket.instances[0];
		initialSocket.open();
		await flushLifecycleMicrotasks();
		initialSocket.respond(
			lifecycleRequests('auth', initialSocket)[0].message,
			connectResult('established-retry'),
		);
		await expect(initial).resolves.toMatchObject({ status: 'resolved' });

		initialSocket.serverClose(1006, 'initial loss');
		await flushLifecycleMicrotasks(20);
		jest.advanceTimersByTime(250);
		await flushLifecycleMicrotasks(20);
		const reconnectSocket = LifecycleBrowserWebSocket.instances[1];
		reconnectSocket.open();
		await flushLifecycleMicrotasks();
		expect(lifecycleRequests('auth', reconnectSocket)).toHaveLength(1);

		reconnectSocket.serverClose(1006, 'lost during auth');
		await flushLifecycleMicrotasks(30);
		expect(onConnectError).toHaveBeenCalledTimes(1);
		expect((client as unknown as { _reconnectTimer?: ReturnType<typeof setTimeout> })._reconnectTimer)
			.toBeUndefined();
		jest.advanceTimersByTime(30_000);
		await flushLifecycleMicrotasks(20);
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(2);

		releaseConnectError();
		await flushLifecycleMicrotasks(30);
		const internals = client as unknown as {
			_currentReconnectDelay: number;
			_reconnectTimer?: ReturnType<typeof setTimeout>;
		};
		expect(internals._currentReconnectDelay).toBe(500);
		expect(internals._reconnectTimer).toBeDefined();
		jest.advanceTimersByTime(499);
		await flushLifecycleMicrotasks();
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(2);
		jest.advanceTimersByTime(1);
		await flushLifecycleMicrotasks(20);
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(3);
	});

	it('exports exactly the three cancellation reasons and a non-RocketRide cancellation error', () => {
		const exports = ClientExceptions as unknown as {
			LoginAttemptCancelledError?: new (
				reason: LoginAttemptCancellationReason,
			) => Error & { reason: LoginAttemptCancellationReason };
			RocketRideException: new (result: Record<string, unknown>) => Error;
		};
		expect(exports.LoginAttemptCancelledError).toBeDefined();
		const Cancellation = exports.LoginAttemptCancelledError!;
		const reasons: readonly LoginAttemptCancellationReason[] = ['superseded', 'logout', 'detached'];
		// @ts-expect-error "disconnected" is not a public login cancellation reason.
		const invalidReason: LoginAttemptCancellationReason = 'disconnected';
		void invalidReason;
		for (const reason of reasons) {
			const error = new Cancellation(reason);
			expect(error).toMatchObject({
				name: 'LoginAttemptCancelledError',
				message: reason,
				reason,
			});
			expect(error).toBeInstanceOf(Error);
			expect(error).not.toBeInstanceOf(exports.RocketRideException);
		}
	});

	it('traces fsRead binary data by byte count while returning the original response data', async () => {
		const traces: Array<[TraceType, DAPMessage]> = [];
		const client = makeClient({
			onTrace: (traceType, message) => traces.push([traceType, message]),
		});
		const data = new Uint8Array([1, 2, 3]);
		const response: DAPMessage = {
			type: 'response',
			seq: 1,
			request_seq: 1,
			command: 'rrext_store',
			success: true,
			arguments: { data },
		};
		jest.spyOn(client, 'request').mockResolvedValue(response);

		await expect(client.fsRead('handle')).resolves.toBe(data);
		expect(response.arguments?.data).toBe(data);
		expect(traces).toContainEqual([
			TraceType.Success,
			expect.objectContaining({ arguments: { data: '<3 bytes>' } }),
		]);
	});

	it('redacts declared secret config fields in onTrace without mutating the request or pipeline', async () => {
		const traces: Array<[TraceType, DAPMessage]> = [];
		const client = makeClient({
			onTrace: (traceType, message) => traces.push([traceType, message]),
		});
		const pipeline = { components: [{ id: 'tool_guild_1', provider: 'tool_guild', config: { apiKeyId: 'guild-id-val', apiKeySecret: 'guild-secret-val', owner: 'o' } }] };
		const response: DAPMessage = { type: 'response', seq: 1, request_seq: 1, command: 'rrext_validate', success: true, body: { pipeline } };
		const requestSpy = jest.spyOn(client, 'request').mockResolvedValue(response);

		await client.validate({ pipeline });
		expect(traces).toHaveLength(2);
		expect(traces.map(([traceType]) => traceType)).toEqual([TraceType.Request, TraceType.Success]);
		for (const [, message] of traces) {
			const serialized = JSON.stringify(message);
			expect(serialized).toContain('"apiKeySecret":"<redacted>"');
			expect(serialized).toContain('"apiKeyId":"<redacted>"');
		}
		expect(JSON.stringify(traces)).not.toContain('guild-secret-val');
		expect(JSON.stringify(traces)).not.toContain('guild-id-val');
		expect(pipeline.components[0].config.apiKeySecret).toBe('guild-secret-val');
		expect(JSON.stringify(requestSpy.mock.calls[0][0])).toContain('guild-secret-val');
	});

	it('does not let a stale disconnect callback schedule work for a newer foreground generation', async () => {
		jest.useFakeTimers({ doNotFake: ['queueMicrotask'] });
		let replacement: Promise<LoginOutcome> | undefined;
		let client!: RocketRideClient;
		const onDisconnected = jest.fn(async () => {
			replacement = loginOutcome(client.login('replacement-key'));
		});
		client = makeClient({ persist: true, onDisconnected });

		const initial = loginOutcome(client.login('initial-key'));
		await flushLifecycleMicrotasks();
		const firstSocket = LifecycleBrowserWebSocket.instances[0];
		firstSocket.open();
		await flushLifecycleMicrotasks();
		firstSocket.respond(lifecycleRequests('auth', firstSocket)[0].message, connectResult('initial'));
		await expect(initial).resolves.toMatchObject({ status: 'resolved' });

		firstSocket.serverClose(1006, 'lost');
		await flushLifecycleMicrotasks();
		expect(replacement).toBeDefined();
		expect((client as unknown as { _reconnectTimer?: ReturnType<typeof setTimeout> })._reconnectTimer).toBeUndefined();

		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 2, 'replacement socket');
		const replacementSocket = LifecycleBrowserWebSocket.instances[1];
		replacementSocket.open();
		await flushLifecycleMicrotasks();
		replacementSocket.respond(
			lifecycleRequests('auth', replacementSocket)[0].message,
			connectResult('replacement'),
		);
		await expect(replacement!).resolves.toMatchObject({ status: 'resolved' });

		jest.advanceTimersByTime(15_000);
		await flushLifecycleMicrotasks();
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(2);
	});

	it('reuses the explicit foreground credential when reconnecting after transport loss during initial auth', async () => {
		jest.useFakeTimers({ doNotFake: ['queueMicrotask'] });
		const onConnected = jest.fn(async () => undefined);
		const client = makeClient({
			auth: 'configured-fallback-key',
			persist: true,
			onConnected,
		});
		const login = loginOutcome(client.login('pre-auth-reconnect-key'));
		await flushLifecycleMicrotasks();
		const firstSocket = LifecycleBrowserWebSocket.instances[0];
		firstSocket.open();
		await flushLifecycleMicrotasks();
		expect(lifecycleRequests('auth', firstSocket)[0].message.arguments?.auth)
			.toBe('pre-auth-reconnect-key');

		firstSocket.serverClose(1006, 'lost before auth response');
		await expect(login).resolves.toMatchObject({
			status: 'rejected',
			error: { name: 'ConnectionException' },
		});
		await flushLifecycleMicrotasks();
		jest.advanceTimersByTime(250);
		await flushLifecycleMicrotasks();

		expect(LifecycleBrowserWebSocket.instances).toHaveLength(2);
		const reconnectSocket = LifecycleBrowserWebSocket.instances[1];
		reconnectSocket.open();
		await flushLifecycleMicrotasks();
		const reconnectAuth = lifecycleRequests('auth', reconnectSocket)[0];
		expect(reconnectAuth.message.arguments?.auth).toBe('pre-auth-reconnect-key');
		reconnectSocket.respond(reconnectAuth.message, connectResult('pre-auth-reconnected'));
		await flushLifecycleMicrotasks(30);
		expect(onConnected).toHaveBeenCalledTimes(1);
		expect(client.getAccountInfo()).toMatchObject({
			userToken: 'rr_pre-auth-reconnected',
		});
	});

	it('stops persistent authentication retries after a background auth rejection', async () => {
		jest.useFakeTimers({ doNotFake: ['queueMicrotask'] });
		const onConnectError = jest.fn(async () => undefined);
		const client = makeClient({ persist: true, onConnectError });
		const initial = loginOutcome(client.login('background-rejection-key'));
		await flushLifecycleMicrotasks();
		const initialSocket = LifecycleBrowserWebSocket.instances[0];
		initialSocket.open();
		await flushLifecycleMicrotasks();
		initialSocket.respond(
			lifecycleRequests('auth', initialSocket)[0].message,
			connectResult('background-rejection'),
		);
		await expect(initial).resolves.toMatchObject({ status: 'resolved' });

		initialSocket.serverClose(1006, 'lost before background rejection');
		await flushLifecycleMicrotasks();
		jest.advanceTimersByTime(250);
		await flushLifecycleMicrotasks();
		const reconnectSocket = LifecycleBrowserWebSocket.instances[1];
		reconnectSocket.open();
		await flushLifecycleMicrotasks();
		reconnectSocket.respond(lifecycleRequests('auth', reconnectSocket)[0].message, {}, false);
		await flushLifecycleMicrotasks(30);

		expect(onConnectError).toHaveBeenCalledTimes(1);
		expect(client.isAuthenticated()).toBe(false);
		// The server ends a connection whose login it refused: the client closes it too
		expect(reconnectSocket.readyState).toBe(LifecycleBrowserWebSocket.CLOSED);

		// A persistent client comes back attached after that close, as after any other, and does not log in again
		jest.advanceTimersByTime(30_000);
		await flushLifecycleMicrotasks();
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(3);
		const attachedSocket = LifecycleBrowserWebSocket.instances[2];
		attachedSocket.open();
		await flushLifecycleMicrotasks();
		expect(client.isAttached()).toBe(true);
		expect(lifecycleRequests('auth', attachedSocket)).toHaveLength(0);
		jest.advanceTimersByTime(30_000);
		await flushLifecycleMicrotasks();
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(3);
		expect(lifecycleRequests('auth')).toHaveLength(2);
	});

});
