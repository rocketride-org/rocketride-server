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
 * An app's own pipe, by reference (R252) — no server required.
 *
 * `use({ app })`, `submit({ app })` and `validate({ app })` send
 * `app: { appId, pipe, version }` in place of a pipeline; the server loads the
 * pipe from that version of the app. The client sends all three or refuses
 * before any request: `app` is one of the exactly-one choices, no `token` or
 * `appId` rides beside it, and a missing `appId` or `version` (which the
 * app's client fills on the shell) is said here. The Python client's
 * `tests/test_app_pipe.py` pins the same wire.
 */

import { RocketRideClient } from '../src/client';
import { describe, it, expect } from '@jest/globals';

/** The app pipe every call names. */
const APP = { appId: 'store.viewer', pipe: 'pipelines/doc.pipe', version: 3 };

/** A detached client shell recording what each verb would send. */
function makeClientShell(): { client: RocketRideClient; calls: Array<{ command: string; args: Record<string, unknown> }> } {
	const calls: Array<{ command: string; args: Record<string, unknown> }> = [];
	const client = Object.create(RocketRideClient.prototype) as RocketRideClient;
	const shell = client as unknown as Record<string, unknown>;
	shell._env = { ROCKETRIDE_X: '1', OTHER: 'not sent' };
	shell.call = async (command: string, args: Record<string, unknown>) => {
		calls.push({ command, args });
		return { token: 'ctl-1', errors: [], warnings: [] };
	};
	shell.buildRequest = (command: string, fields: { arguments: Record<string, unknown> }) => ({ command, ...fields });
	shell.request = async (request: { command: string; arguments: Record<string, unknown> }) => {
		calls.push({ command: request.command, args: request.arguments });
		return { success: true, body: { token: 'ctl-1', resolved: '@me' } };
	};
	shell.debugMessage = () => undefined;
	return { client, calls };
}

describe('an app pipe by reference', () => {
	it('use() sends app in place of a pipeline, with the source as an argument and the pipe as the display name', async () => {
		const { client, calls } = makeClientShell();
		await client.use({ app: APP, source: 'webhook_1', useExisting: true });
		expect(calls).toHaveLength(1);
		const { command, args } = calls[0];
		expect(command).toBe('execute');
		expect(args.app).toEqual(APP);
		expect(args.pipeline).toBeUndefined();
		expect(args.source).toBe('webhook_1');
		expect(args.useExisting).toBe(true);
		expect(args.name).toBe('doc');
		expect(args).not.toHaveProperty('env');
	});

	it('use() still takes its released env option and sends none of it', async () => {
		const { client, calls } = makeClientShell();
		await client.use({ app: APP, env: { ROCKETRIDE_MODEL: 'large' } });
		expect(calls).toHaveLength(1);
		expect(calls[0].args).not.toHaveProperty('env');
	});

	it('submit() sends app as its fourth exactly-one choice, a spec call with no client environment', async () => {
		const { client, calls } = makeClientShell();
		await client.submit({ app: APP, data: 'hi' });
		const { command, args } = calls[0];
		expect(command).toBe('rrext_submit');
		expect(args.app).toEqual(APP);
		expect(args).not.toHaveProperty('env');
		expect(args.pipeline).toBeUndefined();
		expect(args.name).toBeUndefined();
	});

	it('validate() sends app in place of a pipeline', async () => {
		const { client, calls } = makeClientShell();
		const result = await client.validate({ app: APP });
		expect(calls[0]).toEqual({ command: 'rrext_validate', args: { app: APP } });
		expect(result.errors).toEqual([]);
	});

	it("validate() sends appId beside a pipeline: its connections are keyed in the app's namespace", async () => {
		const { client, calls } = makeClientShell();
		const pipeline = { schema: 2, components: [], project_id: 'p' };
		await client.validate({ pipeline, appId: 'store.viewer' });
		expect(calls[0]).toEqual({ command: 'rrext_validate', args: { pipeline, appId: 'store.viewer' } });
		// Without it, none is sent: the server keys under the session's developer id
		await client.validate({ pipeline });
		expect(calls[1].args).not.toHaveProperty('appId');
	});

	it('refuses app beside a pipeline, a file, a name, a token or an app id, before any request', async () => {
		const { client, calls } = makeClientShell();
		const pipeline = { schema: 2, components: [], project_id: 'p' };
		await expect(client.use({ app: APP, pipeline })).rejects.toThrow('exactly one of pipeline, filepath or app');
		await expect(client.use({ app: APP, filepath: 'x.pipe' })).rejects.toThrow('exactly one of pipeline, filepath or app');
		await expect(client.use({ app: APP, token: 'renamed' })).rejects.toThrow('takes no token');
		await expect(client.use({ app: APP, appId: 'store.viewer' })).rejects.toThrow('takes no appId');
		await expect(client.submit({ app: APP, name: 'acme.docBrain' })).rejects.toThrow('exactly one of name, pipeline, filepath or app');
		await expect(client.submit({ app: APP, appId: 'store.viewer' })).rejects.toThrow('takes no appId');
		await expect(client.validate({ app: APP, pipeline })).rejects.toThrow('exactly one of pipeline or app');
		await expect(client.validate({})).rejects.toThrow('exactly one of pipeline or app');
		await expect(client.validate({ app: APP, appId: 'store.viewer' })).rejects.toThrow('takes no appId');
		expect(calls).toEqual([]);
	});

	it('refuses a pipeline beside a file, before any request', async () => {
		const { client, calls } = makeClientShell();
		const pipeline = { schema: 2, components: [], project_id: 'p' };
		await expect(client.use({ pipeline, filepath: 'x.pipe' })).rejects.toThrow('exactly one of pipeline, filepath or app');
		expect(calls).toEqual([]);
	});

	it('says what is missing when appId or version is not given', async () => {
		const { client, calls } = makeClientShell();
		await expect(client.use({ app: { pipe: APP.pipe } })).rejects.toThrow('app needs appId and version');
		await expect(client.submit({ app: { pipe: APP.pipe, appId: APP.appId } })).rejects.toThrow('app needs appId and version');
		await expect(client.use({ app: { ...APP, version: 3.5 } })).rejects.toThrow('app needs appId and version');
		await expect(client.validate({ app: { pipe: '', appId: APP.appId, version: 3 } })).rejects.toThrow('app.pipe is required');
		expect(calls).toEqual([]);
	});

	// R300: a dev preview (no loaded version) or a local.* preview (no registry
	// name) reaches here with nothing filled, so the refusal names what to pass
	// and claims nobody fills it
	it('names what to pass for appId with no version, and claims no one fills it', async () => {
		const { client, calls } = makeClientShell();
		let message = '';
		try {
			await client.use({ app: { pipe: APP.pipe, appId: APP.appId } });
		} catch (err) {
			message = err instanceof Error ? err.message : String(err);
		}
		expect(message).toContain("pass the app's registry name (developerId.slug) and a deployed version the server serves you");
		expect(message).toContain('a dev preview has no version unless the app names one');
		// A local preview has no registry name and no version: the message names the pipeline-body alternative
		expect(message).toContain('for a local preview pass the pipeline body as `pipeline` instead of `app`');
		expect(message).not.toContain('fills');
		expect(calls).toEqual([]);
	});
});
