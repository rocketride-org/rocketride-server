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

import { randomUUID } from 'crypto';
import { RocketRideClient, TASK_STATE, UPLOAD_RESULT, PIPELINE_RESULT, DAPMessage, TraceType } from '../src/client';
import { describe, it, expect, beforeEach, afterEach, beforeAll, jest } from '@jest/globals';
import { getEchoPipeline } from './echo.pipeline';
import { withTimeoutGuard } from './timeoutGuard';
import { LifecycleBrowserWebSocket, connectResult, flushLifecycleMicrotasks, lifecycleRequests, lifecycleSettlesSoon, loginOutcome, waitForLifecycle } from './lifecycleSocket';
import type { LoginOutcome } from './lifecycleSocket';

/**
 * Environment Variables:
 *
 * 	ROCKETRIDE_APIKEY - General API key for RocketRide server
 */

// Test configuration
const TEST_CONFIG = {
	uri: process.env.ROCKETRIDE_URI || 'http://localhost:5565',
	auth: process.env.ROCKETRIDE_APIKEY || 'MYAPIKEY',
	timeout: 120000, // 120 second timeout for integration tests (CI runners can be slow)
};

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
			'should validate pipeline with implied source from component mode',
			async () => {
				// Pipeline with no explicit source field — webhook_1 has config.mode == 'Source'
				const pipeline = {
					schema: 2,
					components: [
						{
							id: 'webhook_1',
							provider: 'webhook',
							config: { hideForm: true, mode: 'Source', type: 'webhook' },
						},
						{
							id: 'response_1',
							provider: 'response',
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

		beforeEach(async () => {
			await client.connect();
			pipelineToken = undefined;
		});

		afterEach(async () => {
			// Clean up the task the test started, by the address use() returned
			if (pipelineToken) {
				await ensureCleanPipeline(client, pipelineToken);
			}
		});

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
	});

	describe('Services Operations', () => {
		beforeEach(async () => {
			await client.connect();
		});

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
			// Clean up all pipelines with a bounded timeout so teardown never hangs
			await withTimeoutGuard(
				Promise.all(
					pipelineTokens.map(async (token) => {
						try {
							await client.terminate(token);
						} catch {
							// Ignore cleanup errors
						}
					})
				),
				15000,
				'pipeline cleanup'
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
});

describe('RocketRideClient SSE dispatch', () => {
	/** An apaevt_sse event as the server delivers it. */
	const sse = (pipeId: number, traceId: string, type: string): DAPMessage => ({
		type: 'event',
		seq: 1,
		event: 'apaevt_sse',
		body: { pipeId, traceId, type, data: {} },
	});

	it('routes by traceId, so a late event of a closed pipe never reaches the next pipe on its slot', async () => {
		const client = new RocketRideClient({ auth: 'test-key', uri: 'http://localhost:5565' });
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
		// The server still narrows each subscription by slot
		expect(setEvents.mock.calls).toEqual([
			['=control/1234abcd', ['SSE'], 7],
			['=control/1234abcd', [], 7],
			['=control/1234abcd', ['SSE'], 7],
		]);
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

	it('coalesces identical foreground logins into one auth, monitor restore, account result, and callback', async () => {
		const onConnected = jest.fn(async () => undefined);
		const client = makeClient({ onConnected });
		await client.addMonitor({ token: 'task-1' }, ['output']);

		const first = loginOutcome(client.login('same-key'));
		const second = loginOutcome(client.login('same-key'));
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 1, 'coalesced socket');
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(1);

		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await waitForLifecycle(() => lifecycleRequests('auth').length >= 1, 'auth request');
		expect(lifecycleRequests('auth')).toHaveLength(1);
		const auth = lifecycleRequests('auth')[0];
		socket.respond(auth.message, connectResult('same'));

		await waitForLifecycle(() => lifecycleRequests('rrext_monitor').length >= 1, 'monitor restore');
		expect(lifecycleRequests('rrext_monitor')).toHaveLength(1);
		const monitor = lifecycleRequests('rrext_monitor')[0];
		socket.respond(monitor.message, {});

		await expect(first).resolves.toMatchObject({ status: 'resolved', value: { userToken: 'rr_same' } });
		await expect(second).resolves.toMatchObject({ status: 'resolved', value: { userToken: 'rr_same' } });
		expect(client.getAccountInfo()).toMatchObject({ userToken: 'rr_same' });
		expect(onConnected).toHaveBeenCalledTimes(1);
	});

	it('coalesces equivalent PKCE credentials regardless of property insertion order', async () => {
		const client = makeClient();
		const firstCredential = {
			code: 'pkce-code',
			verifier: 'pkce-verifier',
			redirectUri: 'https://example.test/callback',
		};
		const secondCredential = {
			redirectUri: 'https://example.test/callback',
			verifier: 'pkce-verifier',
			code: 'pkce-code',
		};

		const first = loginOutcome(client.login(firstCredential));
		const second = loginOutcome(client.login(secondCredential));
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length >= 1, 'PKCE socket');
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(1);
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await waitForLifecycle(() => lifecycleRequests('auth', socket).length === 1, 'PKCE auth');
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('pkce'));

		await expect(first).resolves.toMatchObject({ status: 'resolved' });
		await expect(second).resolves.toMatchObject({ status: 'resolved' });
		expect(lifecycleRequests('auth', socket)).toHaveLength(1);
	});

	it('joins a matching accepted operation while onConnected is held and shares its exact cancellation', async () => {
		let releaseConnected!: () => void;
		const connectedGate = new Promise<void>((resolve) => {
			releaseConnected = resolve;
		});
		const onConnected = jest.fn(async () => connectedGate);
		const client = makeClient({ onConnected });

		const first = loginOutcome(client.login('held-connected-key'));
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 1, 'held callback socket');
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await waitForLifecycle(() => lifecycleRequests('auth', socket).length === 1, 'held callback auth');
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('held'));
		await waitForLifecycle(() => onConnected.mock.calls.length === 1, 'held onConnected callback');

		const second = loginOutcome(client.login('held-connected-key'));
		await expect(lifecycleSettlesSoon(second)).resolves.toEqual({ status: 'pending' });

		const detached = client.detach();
		const [firstResult, secondResult] = await Promise.all([first, second]);
		expect(firstResult).toMatchObject({
			status: 'rejected',
			error: { name: 'LoginAttemptCancelledError', reason: 'detached' },
		});
		expect(secondResult).toMatchObject({
			status: 'rejected',
			error: { name: 'LoginAttemptCancelledError', reason: 'detached' },
		});
		if (firstResult.status !== 'rejected' || secondResult.status !== 'rejected') {
			throw new Error('Expected both joined callers to reject');
		}
		expect(secondResult.error).toBe(firstResult.error);
		await detached;
		releaseConnected();
		await flushLifecycleMicrotasks();
	});

	it('does not join an in-flight login through a credential retained from the previous identity', async () => {
		const client = makeClient();
		const initial = loginOutcome(client.login('initial-key'));
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 1, 'initial identity socket');
		const initialSocket = LifecycleBrowserWebSocket.instances[0];
		initialSocket.open();
		await waitForLifecycle(() => lifecycleRequests('auth', initialSocket).length === 1, 'initial identity auth');
		initialSocket.respond(lifecycleRequests('auth', initialSocket)[0].message, connectResult('initial'));
		await expect(initial).resolves.toMatchObject({ status: 'resolved' });

		const replacement = loginOutcome(client.login('replacement-key'));
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 2, 'replacement identity socket');
		const replacementSocket = LifecycleBrowserWebSocket.instances[1];
		replacementSocket.open();
		await waitForLifecycle(
			() => lifecycleRequests('auth', replacementSocket).length === 1,
			'replacement identity auth',
		);

		const returnToInitial = loginOutcome(client.login('rr_initial'));
		await expect(replacement).resolves.toMatchObject({
			status: 'rejected',
			error: { name: 'LoginAttemptCancelledError', reason: 'superseded' },
		});
		await waitForLifecycle(
			() => LifecycleBrowserWebSocket.instances.length === 3,
			'credential-specific replacement socket',
		);
		const finalSocket = LifecycleBrowserWebSocket.instances[2];
		finalSocket.open();
		await waitForLifecycle(() => lifecycleRequests('auth', finalSocket).length === 1, 'final identity auth');
		finalSocket.respond(lifecycleRequests('auth', finalSocket)[0].message, connectResult('returned'));

		await expect(returnToInitial).resolves.toMatchObject({
			status: 'resolved',
			value: { userToken: 'rr_returned' },
		});
	});

	it('clears identity published by an accepted callback-held login before its replacement authenticates', async () => {
		let releaseFirstConnected!: () => void;
		const firstConnectedGate = new Promise<void>((resolve) => {
			releaseFirstConnected = resolve;
		});
		const onConnected = jest.fn(async () => {
			if (onConnected.mock.calls.length === 1) await firstConnectedGate;
		});
		const client = makeClient({ onConnected });

		const first = loginOutcome(client.login('callback-held-a'));
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 1, 'callback-held A socket');
		const firstSocket = LifecycleBrowserWebSocket.instances[0];
		firstSocket.open();
		await waitForLifecycle(() => lifecycleRequests('auth', firstSocket).length === 1, 'callback-held A auth');
		firstSocket.respond(lifecycleRequests('auth', firstSocket)[0].message, connectResult('callback-held-a'));
		await waitForLifecycle(() => onConnected.mock.calls.length === 1, 'first held connected callback');
		expect(client.isAuthenticated()).toBe(true);

		const second = loginOutcome(client.login('callback-held-b'));
		expect(client.isAuthenticated()).toBe(false);
		expect(client.getAccountInfo()).toBeUndefined();
		await expect(first).resolves.toMatchObject({
			status: 'rejected',
			error: { name: 'LoginAttemptCancelledError', reason: 'superseded' },
		});

		releaseFirstConnected();
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 2, 'callback-held B socket');
		const secondSocket = LifecycleBrowserWebSocket.instances[1];
		secondSocket.open();
		await waitForLifecycle(() => lifecycleRequests('auth', secondSocket).length === 1, 'callback-held B auth');
		secondSocket.respond(lifecycleRequests('auth', secondSocket)[0].message, connectResult('callback-held-b'));
		await expect(second).resolves.toMatchObject({
			status: 'resolved',
			value: { userToken: 'rr_callback-held-b' },
		});
	});

	it('supersedes a different-key login, closes its auth transport, and ignores its late response', async () => {
		const onConnected = jest.fn(async () => undefined);
		const client = makeClient({ onConnected });
		const first = loginOutcome(client.login('key-a'));
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 1, 'first socket');
		const firstSocket = LifecycleBrowserWebSocket.instances[0];
		firstSocket.open();
		await waitForLifecycle(() => lifecycleRequests('auth', firstSocket).length === 1, 'first auth');
		const firstAuth = lifecycleRequests('auth', firstSocket)[0];
		const oldOnMessage = firstSocket.onmessage;
		if (!oldOnMessage) throw new Error('Expected the old response handler to be installed');

		const second = loginOutcome(client.login('key-b'));
		await expect(lifecycleSettlesSoon(first)).resolves.toMatchObject({
			status: 'rejected',
			error: { name: 'LoginAttemptCancelledError', reason: 'superseded' },
		});
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 2, 'replacement socket');
		const secondSocket = LifecycleBrowserWebSocket.instances[1];
		expect(firstSocket.readyState).toBe(LifecycleBrowserWebSocket.CLOSED);

		secondSocket.open();
		await waitForLifecycle(() => lifecycleRequests('auth', secondSocket).length === 1, 'second auth');
		const secondAuth = lifecycleRequests('auth', secondSocket)[0];
		secondSocket.respond(secondAuth.message, connectResult('b'));
		await expect(second).resolves.toMatchObject({ status: 'resolved', value: { userToken: 'rr_b' } });

		oldOnMessage.call(firstSocket, {
			data: JSON.stringify({
				type: 'response',
				seq: 10_000 + (firstAuth.message.seq ?? 0),
				request_seq: firstAuth.message.seq,
				command: firstAuth.message.command,
				success: true,
				body: connectResult('a'),
			}),
		} as MessageEvent);
		await flushLifecycleMicrotasks();
		expect(client.getAccountInfo()).toMatchObject({ userToken: 'rr_b' });
		expect(onConnected).toHaveBeenCalledTimes(1);
	});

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

	it.each([
		['logout', 'attach', 'logout'],
		['detach', 'attach', 'detached'],
		['logout', 'auth', 'logout'],
		['detach', 'auth', 'detached'],
		['logout', 'monitor restoration', 'logout'],
		['detach', 'monitor restoration', 'detached'],
	] as const)(
		'%s during %s cancels all login waiters and preserves the requested terminal state',
		async (action, phase, reason) => {
			const onConnected = jest.fn(async () => undefined);
			const client = makeClient({ onConnected });
			if (phase === 'monitor restoration') {
				await client.addMonitor({ token: 'task-phase' }, ['output']);
			}

			const firstLogin = loginOutcome(client.login('phase-key'));
			const secondLogin = loginOutcome(client.login('phase-key'));
			await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 1, 'phase socket');
			const socket = LifecycleBrowserWebSocket.instances[0];
			if (phase !== 'attach') {
				socket.open();
				await waitForLifecycle(() => lifecycleRequests('auth', socket).length === 1, 'phase auth');
			}
			if (phase === 'monitor restoration') {
				const auth = lifecycleRequests('auth', socket)[0];
				socket.respond(auth.message, connectResult('phase'));
				await waitForLifecycle(
					() => lifecycleRequests('rrext_monitor', socket).length === 1,
					'held monitor restore',
				);
			}

			const terminal = action === 'logout' ? client.logout() : client.detach();
			const [firstResult, secondResult] = await Promise.all([firstLogin, secondLogin]);
			expect(firstResult).toMatchObject({
				status: 'rejected',
				error: { name: 'LoginAttemptCancelledError', reason },
			});
			expect(secondResult).toMatchObject({
				status: 'rejected',
				error: { name: 'LoginAttemptCancelledError', reason },
			});
			if (firstResult.status !== 'rejected' || secondResult.status !== 'rejected') {
				throw new Error('Expected both coalesced login waiters to reject');
			}
			expect(secondResult.error).toBe(firstResult.error);

			if (action === 'logout') {
				await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 2, 'fresh anonymous socket');
				const anonymousSocket = LifecycleBrowserWebSocket.instances[1];
				expect(anonymousSocket).not.toBe(socket);
				anonymousSocket.open();
				await terminal;
				expect(client.isAttached()).toBe(true);
				expect(client.isAuthenticated()).toBe(false);
				expect(lifecycleRequests('auth', anonymousSocket)).toHaveLength(0);
			} else {
				await terminal;
				expect(client.isAttached()).toBe(false);
				expect(client.isAuthenticated()).toBe(false);
			}
			expect(onConnected).not.toHaveBeenCalled();
		},
	);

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

	it('never writes credentials or operation keys to protocol logs', async () => {
		const protocolMessages: string[] = [];
		const traceMessages: DAPMessage[] = [];
		const client = makeClient({
			onProtocolMessage: (message) => protocolMessages.push(message),
			onTrace: (_traceType, message) => traceMessages.push(message),
		});
		const login = loginOutcome(client.login('do-not-log-this-key'));
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 1, 'logging socket');
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await waitForLifecycle(() => lifecycleRequests('auth', socket).length === 1, 'logging auth');
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('logging'));
		await expect(login).resolves.toMatchObject({ status: 'resolved' });

		client.setEnv({ ROCKETRIDE_APIKEY: 'nested-do-not-log-this-key' });
		const use = client.use({ pipeline: getEchoPipeline(), token: 'task-do-not-log-this-token' });
		await waitForLifecycle(() => lifecycleRequests('execute', socket).length === 1, 'logging execute');
		socket.respond(lifecycleRequests('execute', socket)[0].message, { token: 'logging-task' });
		await use;

		expect(protocolMessages.join('\n')).not.toContain('do-not-log-this-key');
		expect(protocolMessages.join('\n')).not.toContain('nested-do-not-log-this-key');
		expect(protocolMessages.join('\n')).not.toContain('task-do-not-log-this-token');
		expect(protocolMessages.join('\n')).not.toContain('logging-task');
		expect(JSON.stringify(traceMessages)).not.toContain('nested-do-not-log-this-key');
		expect(JSON.stringify(traceMessages)).not.toContain('task-do-not-log-this-token');
		expect(JSON.stringify(traceMessages)).not.toContain('logging-task');
		expect(traceMessages).toContainEqual(expect.objectContaining({
			arguments: expect.objectContaining({
				env: expect.objectContaining({ ROCKETRIDE_APIKEY: '<redacted>' }),
			}),
		}));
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

	it('completes best-effort monitor restoration before publishing connected', async () => {
		const onConnected = jest.fn(async () => undefined);
		const client = makeClient({ onConnected });
		await client.addMonitor({ token: 'best-effort-monitor' }, ['output']);

		const login = loginOutcome(client.login('best-effort-key'));
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 1, 'best-effort socket');
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await waitForLifecycle(() => lifecycleRequests('auth', socket).length === 1, 'best-effort auth');
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('best-effort'));
		await waitForLifecycle(
			() => lifecycleRequests('rrext_monitor', socket).length === 1,
			'best-effort monitor request',
		);
		expect(onConnected).not.toHaveBeenCalled();
		socket.respond(lifecycleRequests('rrext_monitor', socket)[0].message, {}, false);

		await expect(login).resolves.toMatchObject({ status: 'resolved' });
		expect(onConnected).toHaveBeenCalledTimes(1);
	});

	it('suppresses downstream publication when an old event resumes after transport replacement', async () => {
		let releaseSse!: () => void;
		const sseGate = new Promise<void>((resolve) => {
			releaseSse = resolve;
		});
		let sseStarted = false;
		const onEvent = jest.fn(async (_message: DAPMessage) => undefined);
		const client = makeClient({ onEvent });
		client._sseTraceCallbacks.set('n.e.7', async () => {
			sseStarted = true;
			await sseGate;
		});

		const initial = loginOutcome(client.login('event-a'));
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 1, 'event A socket');
		const oldSocket = LifecycleBrowserWebSocket.instances[0];
		oldSocket.open();
		await waitForLifecycle(() => lifecycleRequests('auth', oldSocket).length === 1, 'event A auth');
		oldSocket.respond(lifecycleRequests('auth', oldSocket)[0].message, connectResult('event-a'));
		await expect(initial).resolves.toMatchObject({ status: 'resolved' });

		const oldOnMessage = oldSocket.onmessage;
		if (!oldOnMessage) throw new Error('Expected old event handler');
		oldOnMessage.call(oldSocket, {
			data: JSON.stringify({
				type: 'event',
				seq: 81,
				event: 'apaevt_sse',
				body: { pipeId: 7, traceId: 'n.e.7', type: 'chunk', data: { value: 'old' } },
			}),
		} as MessageEvent);
		await waitForLifecycle(() => sseStarted, 'held old SSE callback');

		const replacement = loginOutcome(client.login('event-b'));
		await flushLifecycleMicrotasks();
		releaseSse();
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 2, 'event B socket');
		const newSocket = LifecycleBrowserWebSocket.instances[1];
		newSocket.open();
		await waitForLifecycle(() => lifecycleRequests('auth', newSocket).length === 1, 'event B auth');
		newSocket.respond(lifecycleRequests('auth', newSocket)[0].message, connectResult('event-b'));
		await expect(replacement).resolves.toMatchObject({ status: 'resolved' });

		expect(onEvent).not.toHaveBeenCalled();
		newSocket.onmessage?.({
			data: JSON.stringify({ type: 'event', seq: 82, event: 'new-event', body: {} }),
		} as MessageEvent);
		await waitForLifecycle(() => onEvent.mock.calls.length === 1, 'new event publication');
		expect(onEvent).toHaveBeenCalledWith(expect.objectContaining({ event: 'new-event' }));
	});

	it('keeps authenticated identity when attach targets the already attached endpoint', async () => {
		const client = makeClient();
		const login = loginOutcome(client.login('attach-no-op-key'));
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 1, 'attach no-op socket');
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await waitForLifecycle(() => lifecycleRequests('auth', socket).length === 1, 'attach no-op auth');
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('attach-no-op'));
		await expect(login).resolves.toMatchObject({ status: 'resolved' });
		const account = client.getAccountInfo();

		await client.attach('https://one.example.test');

		expect(LifecycleBrowserWebSocket.instances).toHaveLength(1);
		expect(client.isAttached()).toBe(true);
		expect(client.isAuthenticated()).toBe(true);
		expect(client.getAccountInfo()).toBe(account);
		expect(lifecycleRequests('deauth', socket)).toHaveLength(0);
	});

	it('disconnect sends deauth exactly once before closing the authenticated socket', async () => {
		const client = makeClient();
		const login = loginOutcome(client.login('serial-disconnect-key'));
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 1, 'serial socket');
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await waitForLifecycle(() => lifecycleRequests('auth', socket).length === 1, 'serial auth');
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('serial'));
		await expect(login).resolves.toMatchObject({ status: 'resolved' });

		const disconnected = client.disconnect();
		await waitForLifecycle(() => lifecycleRequests('deauth', socket).length === 1, 'serial deauth');
		expect(socket.readyState).toBe(LifecycleBrowserWebSocket.OPEN);
		socket.respond(lifecycleRequests('deauth', socket)[0].message, {});
		await disconnected;

		expect(lifecycleRequests('deauth', socket)).toHaveLength(1);
		expect(socket.readyState).toBe(LifecycleBrowserWebSocket.CLOSED);
		expect(client.isAttached()).toBe(false);
		expect(client.isAuthenticated()).toBe(false);
	});

	it('a same-endpoint attach supersedes a disconnect held in deauth', async () => {
		const client = makeClient();
		const login = loginOutcome(client.login('disconnect-overlap-key'));
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 1, 'overlap socket');
		const oldSocket = LifecycleBrowserWebSocket.instances[0];
		oldSocket.open();
		await waitForLifecycle(() => lifecycleRequests('auth', oldSocket).length === 1, 'overlap auth');
		oldSocket.respond(lifecycleRequests('auth', oldSocket)[0].message, connectResult('overlap'));
		await expect(login).resolves.toMatchObject({ status: 'resolved' });

		const disconnected = client.disconnect();
		await waitForLifecycle(() => lifecycleRequests('deauth', oldSocket).length === 1, 'held overlap deauth');
		const attached = client.attach('https://one.example.test');
		await waitForLifecycle(
			() => LifecycleBrowserWebSocket.instances.length === 2,
			'replacement anonymous socket',
		);
		const newSocket = LifecycleBrowserWebSocket.instances[1];
		newSocket.open();
		await attached;
		await disconnected;

		expect(oldSocket.readyState).toBe(LifecycleBrowserWebSocket.CLOSED);
		expect(newSocket.readyState).toBe(LifecycleBrowserWebSocket.OPEN);
		expect(client.isAttached()).toBe(true);
		expect(client.isAuthenticated()).toBe(false);
	});

	it('treats foreground replacement as controlled ownership transfer without stale disconnected publication', async () => {
		const onConnected = jest.fn(async () => undefined);
		const onDisconnected = jest.fn(async () => undefined);
		const client = makeClient({ onConnected, onDisconnected });

		const first = loginOutcome(client.login('accepted-a'));
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 1, 'accepted A socket');
		const firstSocket = LifecycleBrowserWebSocket.instances[0];
		firstSocket.open();
		await waitForLifecycle(() => lifecycleRequests('auth', firstSocket).length === 1, 'accepted A auth');
		firstSocket.respond(lifecycleRequests('auth', firstSocket)[0].message, connectResult('accepted-a'));
		await expect(first).resolves.toMatchObject({ status: 'resolved' });

		const second = loginOutcome(client.login('accepted-b'));
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 2, 'accepted B socket');
		// Supersession is intentional control flow, not an unsolicited transport
		// loss: the old generation has no right to publish a disconnected event.
		expect(onDisconnected).not.toHaveBeenCalled();
		const secondSocket = LifecycleBrowserWebSocket.instances[1];
		secondSocket.open();
		await waitForLifecycle(() => lifecycleRequests('auth', secondSocket).length === 1, 'accepted B auth');
		secondSocket.respond(lifecycleRequests('auth', secondSocket)[0].message, connectResult('accepted-b'));
		await expect(second).resolves.toMatchObject({ status: 'resolved' });
		expect(onConnected).toHaveBeenCalledTimes(2);
		expect(onDisconnected).not.toHaveBeenCalled();
	});

	it('keeps foreground authentication rejection on the login promise instead of publishing a reconnect callback', async () => {
		const onConnectError = jest.fn(async () => undefined);
		const client = makeClient({ persist: true, onConnectError });
		const login = loginOutcome(client.login('rejected-key'));
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 1, 'rejected auth socket');
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await waitForLifecycle(() => lifecycleRequests('auth', socket).length === 1, 'rejected auth request');
		socket.respond(lifecycleRequests('auth', socket)[0].message, {}, false);

		await expect(login).resolves.toMatchObject({
			status: 'rejected',
			error: { name: 'AuthenticationException' },
		});
		expect(onConnectError).not.toHaveBeenCalled();
		expect(client.isAttached()).toBe(true);
		expect(client.isAuthenticated()).toBe(false);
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

	it('maps unsolicited transport loss during auth to ConnectionException without disconnected publication', async () => {
		const onDisconnected = jest.fn(async () => undefined);
		const client = makeClient({ onDisconnected });
		const login = loginOutcome(client.login('loss-key'));
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 1, 'loss socket');
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await waitForLifecycle(() => lifecycleRequests('auth', socket).length === 1, 'auth before loss');

		socket.serverClose(1006, 'transport lost');
		await expect(login).resolves.toMatchObject({
			status: 'rejected',
			error: { name: 'ConnectionException' },
		});
		const result = await login;
		if (result.status !== 'rejected') throw new Error('Expected login rejection');
		expect(result.error).not.toMatchObject({ name: 'LoginAttemptCancelledError' });
		expect(onDisconnected).not.toHaveBeenCalled();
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
		expect(client.isAttached()).toBe(true);
		expect(client.isAuthenticated()).toBe(false);
		jest.advanceTimersByTime(30_000);
		await flushLifecycleMicrotasks();
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(2);
	});

	it('publishes one disconnected callback when a completed authenticated session is replaced by attach', async () => {
		const callbacks: string[] = [];
		let client!: RocketRideClient;
		client = makeClient({
			onConnected: async () => { callbacks.push('connected'); },
			onDisconnected: async () => {
				callbacks.push('disconnected');
				expect(client.isAttached()).toBe(false);
				expect(client.isAuthenticated()).toBe(false);
			},
		});
		const login = loginOutcome(client.login('attach-replacement-key'));
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 1, 'authenticated socket');
		const authenticatedSocket = LifecycleBrowserWebSocket.instances[0];
		authenticatedSocket.open();
		await waitForLifecycle(
			() => lifecycleRequests('auth', authenticatedSocket).length === 1,
			'authenticated request',
		);
		authenticatedSocket.respond(
			lifecycleRequests('auth', authenticatedSocket)[0].message,
			connectResult('attach-replacement'),
		);
		await expect(login).resolves.toMatchObject({ status: 'resolved' });

		const attach = client.attach('https://two.example.test');
		await waitForLifecycle(
			() => LifecycleBrowserWebSocket.instances.length === 2,
			'anonymous replacement socket',
		);
		const replacementSocket = LifecycleBrowserWebSocket.instances[1];
		replacementSocket.open();
		await expect(attach).resolves.toBeUndefined();

		expect(callbacks).toEqual(['connected', 'disconnected']);
		expect(client.isAttached()).toBe(true);
		expect(client.isAuthenticated()).toBe(false);
	});

	it('yields attach replacement when its disconnected callback detaches reentrantly', async () => {
		let client!: RocketRideClient;
		const onDisconnected = jest.fn(async () => {
			await client.detach();
		});
		client = makeClient({ onDisconnected });
		const login = loginOutcome(client.login('attach-reentrant-key'));
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 1, 'reentrant source socket');
		const sourceSocket = LifecycleBrowserWebSocket.instances[0];
		sourceSocket.open();
		await waitForLifecycle(
			() => lifecycleRequests('auth', sourceSocket).length === 1,
			'reentrant source auth',
		);
		sourceSocket.respond(
			lifecycleRequests('auth', sourceSocket)[0].message,
			connectResult('attach-reentrant'),
		);
		await expect(login).resolves.toMatchObject({ status: 'resolved' });

		await expect(client.attach('https://two.example.test')).resolves.toBeUndefined();

		expect(onDisconnected).toHaveBeenCalledTimes(1);
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(1);
		expect(sourceSocket.readyState).toBe(LifecycleBrowserWebSocket.CLOSED);
		expect(client.isAttached()).toBe(false);
		expect(client.isAuthenticated()).toBe(false);
	});

	it('delivers a claimed disconnect when cancelled-login cleanup detaches during attach teardown', async () => {
		let releaseConnected!: () => void;
		const connectedGate = new Promise<void>((resolve) => { releaseConnected = resolve; });
		const callbacks: string[] = [];
		let client!: RocketRideClient;
		client = makeClient({
			onConnected: async () => {
				callbacks.push('connected');
				await connectedGate;
			},
			onDisconnected: async () => {
				callbacks.push('disconnected');
			},
		});
		const login = loginOutcome(client.login('attach-claim-race-key').catch(async (error) => {
			callbacks.push('login rejected');
			await client.detach();
			throw error;
		}));
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 1, 'claim-race source socket');
		const sourceSocket = LifecycleBrowserWebSocket.instances[0];
		sourceSocket.open();
		await waitForLifecycle(
			() => lifecycleRequests('auth', sourceSocket).length === 1,
			'claim-race source auth',
		);
		sourceSocket.respond(
			lifecycleRequests('auth', sourceSocket)[0].message,
			connectResult('attach-claim-race'),
		);
		await waitForLifecycle(() => callbacks.includes('connected'), 'held connected callback');

		const attach = client.attach('https://two.example.test');
		await expect(login).resolves.toMatchObject({
			status: 'rejected',
			error: { name: 'LoginAttemptCancelledError', reason: 'superseded' },
		});
		releaseConnected();
		await expect(attach).resolves.toBeUndefined();
		await flushLifecycleMicrotasks();

		expect(callbacks.filter((callback) => callback === 'disconnected')).toHaveLength(1);
		expect(sourceSocket.readyState).toBe(LifecycleBrowserWebSocket.CLOSED);
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(1);
		expect(client.isAttached()).toBe(false);
		expect(client.isAuthenticated()).toBe(false);
	});

	it('logout during a reconnect gap re-attaches anonymously instead of stranding a persist client', async () => {
		const onDisconnected = jest.fn(async () => undefined);
		const client = makeClient({ persist: true, onDisconnected });
		const login = loginOutcome(client.login('reconnect-gap-key'));
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 1, 'gap login socket');
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await waitForLifecycle(() => lifecycleRequests('auth', socket).length === 1, 'gap auth');
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('gap'));
		await expect(login).resolves.toMatchObject({ status: 'resolved' });

		// Drop the connection: persist mode arms the reconnect timer.
		socket.serverClose(1006, 'connection lost');
		await flushLifecycleMicrotasks();
		expect(onDisconnected).toHaveBeenCalledTimes(1);

		// logout() clears that timer; it must leave the client attached anyway.
		const logoutDone = client.logout();
		await waitForLifecycle(
			() => LifecycleBrowserWebSocket.instances.length === 2,
			'post-logout anonymous socket',
		);
		const anonymousSocket = LifecycleBrowserWebSocket.instances[1];
		anonymousSocket.open();
		await logoutDone;
		await flushLifecycleMicrotasks();

		expect(client.isAttached()).toBe(true);
		expect(client.isAuthenticated()).toBe(false);
		// The transport drop already published the balancing disconnect.
		expect(onDisconnected).toHaveBeenCalledTimes(1);
		expect(lifecycleRequests('auth', anonymousSocket)).toHaveLength(0);
	});

	it('logout publishes exactly one balancing onDisconnected for an accepted login', async () => {
		const onDisconnected = jest.fn(async (_reason?: string, _hasError?: boolean) => undefined);
		const client = makeClient({ onDisconnected });
		const login = loginOutcome(client.login('balance-key'));
		await waitForLifecycle(() => LifecycleBrowserWebSocket.instances.length === 1, 'balance socket');
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await waitForLifecycle(() => lifecycleRequests('auth', socket).length === 1, 'balance auth');
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('balance'));
		await expect(login).resolves.toMatchObject({ status: 'resolved' });

		const logoutDone = client.logout();
		await waitForLifecycle(() => lifecycleRequests('deauth', socket).length === 1, 'balance deauth');
		socket.respond(lifecycleRequests('deauth', socket)[0].message, {});
		await logoutDone;

		expect(onDisconnected).toHaveBeenCalledTimes(1);
		expect(onDisconnected).toHaveBeenCalledWith('Logged out', false);
		expect(client.isAttached()).toBe(true);

		// A later transport drop must not publish the retired generation again.
		socket.serverClose(1006, 'late close');
		await flushLifecycleMicrotasks();
		expect(onDisconnected).toHaveBeenCalledTimes(1);
	});
});
