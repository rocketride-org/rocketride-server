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
 * No start or restart sends environment values — no server required.
 *
 * The client's environment is read only for its own connection: `use()`,
 * `submit()` and `restart()` send no `env` argument, whatever the client's
 * `ROCKETRIDE_*` values are, and an `env` an untyped caller still passes is
 * not forwarded. A restart puts its pipeline on the same control, which keeps
 * its id, so the restart resolves to nothing. A control the restart moved off
 * its engine says so in its status (`awaitingRequestAfterRestart`) and in the
 * end the task channel sends (`reason: 'restart'`).
 */

import { RocketRideClient } from '../src/client/client';
import { TASK_STATE } from '../src/client/types/task';
import type { TASK_STATUS } from '../src/client/types/task';
import type { TaskEvent } from '../src/client/types/events';
import { afterEach, describe, it, expect, jest } from '@jest/globals';

const CONTROL_ID = '=control/00000000000000000000000000000000';
const PIPELINE = { schema: 2, project_id: 'docBrain', source: 'webhook_1', components: [] };

/** A recorded request: the command and the arguments it carried. */
interface Sent {
	command: string;
	arguments: Record<string, unknown>;
}

/**
 * A client whose environment holds ROCKETRIDE_* values and one other, over a
 * recorded request path that answers every command with the same control id.
 *
 * @returns The client and the list its requests are recorded in.
 */
function recordingClient(): { client: RocketRideClient; sent: Sent[] } {
	// The environment is passed explicitly so the test never reads process.env
	const client = new RocketRideClient({ env: { ROCKETRIDE_TONE: 'dry', ROCKETRIDE_MODEL: 'small', OTHER: 'x' } });

	// Each request is recorded instead of sent, and answered as the server would
	const sent: Sent[] = [];
	(client as unknown as Record<string, unknown>).request = async (message: Record<string, unknown>) => {
		sent.push({ command: String(message.command), arguments: (message.arguments ?? {}) as Record<string, unknown> });
		return { success: true, body: { token: CONTROL_ID, address: 'acme.docBrain.webhook_1', converged: 'none' } };
	};
	return { client, sent };
}

afterEach(() => {
	jest.restoreAllMocks();
});

describe('no start or restart sends environment values', () => {
	it('sends no env on use(), a spec or name submit(), or a restart', async () => {
		const { client, sent } = recordingClient();

		await client.use({ pipeline: PIPELINE });
		await client.submit({ pipeline: PIPELINE, data: 'x' });
		await client.submit({ name: 'acme.docBrain', data: 'x' });
		await client.restart({ token: CONTROL_ID, projectId: 'docBrain', source: 'webhook_1', pipeline: PIPELINE });
		await client.restart({ token: CONTROL_ID, projectId: 'docBrain', source: 'webhook_1', pipeline: PIPELINE, teamId: 'team-1' });

		expect(sent.map((s) => s.command)).toEqual(['execute', 'rrext_submit', 'rrext_submit', 'restart', 'restart']);
		for (const request of sent) expect(request.arguments).not.toHaveProperty('env');
		expect(sent[4].arguments.teamId).toBe('team-1');
	});

	it('does not forward an env an untyped caller still passes', async () => {
		const { client, sent } = recordingClient();
		const env = { env: { ROCKETRIDE_MODEL: 'large' } };

		await client.use({ pipeline: PIPELINE, ...env } as Parameters<RocketRideClient['use']>[0]);
		await client.submit({ name: 'acme.docBrain', data: 'x', ...env } as Parameters<RocketRideClient['submit']>[0]);
		await client.restart({ token: CONTROL_ID, projectId: 'docBrain', source: 'webhook_1', pipeline: PIPELINE, ...env } as Parameters<RocketRideClient['restart']>[0]);

		for (const request of sent) expect(request.arguments).not.toHaveProperty('env');
	});

	it('says on stderr that use() ignores an env, names nothing of it, and lists it in the result', async () => {
		const { client } = recordingClient();
		const warned = jest.spyOn(console, 'warn').mockImplementation(() => {});
		const printed = jest.spyOn(console, 'log').mockImplementation(() => {});

		const result = await client.use({ pipeline: PIPELINE, env: { ROCKETRIDE_MODEL: 'large' } });

		expect(warned).toHaveBeenCalledTimes(1);
		expect(String(warned.mock.calls[0][0])).toMatch(/ignored/);
		expect(String(warned.mock.calls[0][0])).not.toMatch(/ROCKETRIDE_MODEL|large/);
		expect(printed).not.toHaveBeenCalled();
		expect(result.ignored).toEqual(['env']);
	});

	it.each([{}, { env: undefined }, { env: {} }])('says nothing without one (%j)', async (options) => {
		const { client } = recordingClient();
		const warned = jest.spyOn(console, 'warn').mockImplementation(() => {});

		const result = await client.use({ pipeline: PIPELINE, ...options });

		expect(warned).not.toHaveBeenCalled();
		expect(result).not.toHaveProperty('ignored');
	});

	it('resolves a restart to nothing: the control keeps its id', async () => {
		const { client } = recordingClient();

		const result = await client.restart({ token: CONTROL_ID, projectId: 'docBrain', source: 'webhook_1', pipeline: PIPELINE });

		expect(result).toBeUndefined();
	});
});

describe('a control a restart moved off its engine', () => {
	it('reads its restart signal from the status', async () => {
		// The status the server answers for a moved control: stopped, nothing of the new pipeline run
		const client = new RocketRideClient({ env: {} });
		const moved = { name: 'webhook_1', project_id: 'docBrain', source: 'webhook_1', state: TASK_STATE.CANCELLED, completed: true, status: 'Stopped', awaitingRequestAfterRestart: true };
		(client as unknown as Record<string, unknown>).request = async () => ({ success: true, body: moved });

		const status: TASK_STATUS = await client.getTaskStatus(CONTROL_ID);

		expect(status.awaitingRequestAfterRestart).toBe(true);
		expect(status.state).toBe(TASK_STATE.CANCELLED);
	});

	it('types address, controlId, engine, and engineState on TASK_STATUS', async () => {
		const client = new RocketRideClient({ env: {} });
		const body = {
			name: 'webhook_1',
			project_id: 'docBrain',
			source: 'webhook_1',
			state: TASK_STATE.CANCELLED,
			completed: true,
			status: 'Stopped',
			address: 'acme.docBrain.webhook_1',
			controlId: CONTROL_ID,
			engine: { availability: 'stopped' as const },
			engineState: 'stopped' as const,
		};
		(client as unknown as Record<string, unknown>).request = async () => ({ success: true, body });

		const status: TASK_STATUS = await client.getTaskStatus(CONTROL_ID);

		expect(status.address).toBe('acme.docBrain.webhook_1');
		expect(status.controlId).toBe(CONTROL_ID);
		expect(status.engine?.availability).toBe('stopped');
		expect(status.engineState).toBe('stopped');
	});

	it('types the end the task channel sends with its reason', () => {
		// The lifecycle body the server sends: an end, saying a restart moved the control
		const ended: TaskEvent = { action: 'end', name: 'webhook_1', projectId: 'docBrain', source: 'webhook_1', reason: 'restart' };

		expect(ended.action === 'end' ? ended.reason : undefined).toBe('restart');
	});
});
