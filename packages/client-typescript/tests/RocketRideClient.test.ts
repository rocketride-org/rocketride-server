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
import { describe, it, expect, beforeEach, afterEach, beforeAll, jest } from '@jest/globals';
import { getEchoPipeline } from './echo.pipeline';
import { connectChatLLM, getChatPipeline } from './chat.pipeline';
import { withTimeoutGuard } from './timeoutGuard';
import { LifecycleBrowserWebSocket, connectResult, flushLifecycleMicrotasks, lifecycleRequests, loginOutcome, waitForLifecycle } from './lifecycleSocket';
import type { LoginOutcome } from './lifecycleSocket';
// Skip chat tests when no LLM API key is available (must match env vars used by chat.pipeline.ts)
const hasLLMKey = !!(process.env.ROCKETRIDE_OPENAI_KEY || process.env.ROCKETRIDE_ANTHROPIC_KEY || process.env.ROCKETRIDE_GEMINI_KEY || process.env.ROCKETRIDE_OLLAMA_HOST);
const describeIfLLM = hasLLMKey ? describe : describe.skip;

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

			// The run that took the send reports its status
			const status = await client.getTaskStatus(pipelineToken);
			expect(Object.values(TASK_STATE)).toContain(status.state);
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

				// Its body carries the TASK_STATUS fields the SDK types declare
				const requiredFields = ['name', 'project_id', 'source', 'completed', 'state', 'startTime', 'endTime', 'debuggerAttached', 'status', 'warnings', 'errors', 'currentObject', 'currentSize', 'notes', 'totalSize', 'totalCount', 'completedSize', 'completedCount', 'failedSize', 'failedCount', 'wordsSize', 'wordsCount', 'rateSize', 'rateCount', 'serviceUp', 'exitCode', 'exitMessage', 'pipeflow'];
				const statusBody = statusEvents[0].body;
				for (const field of requiredFields) {
					expect(statusBody).toHaveProperty(field);
				}
				expect(typeof statusBody.name).toBe('string');
				expect(typeof statusBody.project_id).toBe('string');
				expect(typeof statusBody.source).toBe('string');
				expect(typeof statusBody.completed).toBe('boolean');
				expect(typeof statusBody.state).toBe('number');
				expect(Array.isArray(statusBody.warnings)).toBe(true);
				expect(Array.isArray(statusBody.errors)).toBe(true);
				expect(Array.isArray(statusBody.notes)).toBe(true);
				expect(statusBody.pipeflow).toHaveProperty('totalPipes');
				expect(statusBody.pipeflow).toHaveProperty('byPipe');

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

				// Each task event names its action, with the fields that action carries
				for (const event of taskEvents) {
					expect(['running', 'begin', 'end']).toContain(event.body.action);
					if (event.body.action === 'running') {
						expect(Array.isArray(event.body.tasks)).toBe(true);
					} else {
						expect(typeof event.id).toBe('string');
						expect(typeof event.body.projectId).toBe('string');
						expect(typeof event.body.source).toBe('string');
					}
				}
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

	describe('Services Operations', () => {
		beforeEach(async () => {
			await client.connect();
		});

		it(
			'should get a single service',
			async () => {
				const all = await client.getServices();
				expect(all).toHaveProperty('services');
				const serviceNames = Object.keys(all.services as Record<string, unknown>);
				expect(serviceNames.length).toBeGreaterThan(0);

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
			'should handle two independent clients sending concurrently to the same task',
			async () => {
				// Two clients sending concurrently to one task, designed to exercise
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
				// One client alone does NOT exercise this path: it has one monotonic
				// seq counter and never collides with itself.  Two independent clients
				// fanning into one task are the necessary precondition.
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

	it.each([Number.NaN, 0, 2.5])('rejects invalid maxConcurrent: %s', async (maxConcurrent) => {
		const client = new RocketRideClient({ auth: 'test-key', uri: 'http://localhost:5565' });
		const files = [{ file: new File(['file'], 'file.txt', { type: 'text/plain' }) }];

		await expect(client.sendFiles(files, 'task-token', maxConcurrent)).rejects.toThrow(RangeError);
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
