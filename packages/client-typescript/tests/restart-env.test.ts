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
 * `restart()` and a spec `submit()` send the environment `use()` sends — no server required.
 *
 * A restart puts its pipeline on the same control with the client's
 * `ROCKETRIDE_*` values and the per-call `env` laid over them, built by the
 * one helper `use()` and a spec `submit()` use; the control keeps its id, so
 * the restart resolves to nothing. A team's deployed run takes no caller
 * environment, and neither does a name call: only an explicit `env` goes there.
 * A control the restart moved off its engine says so in its status
 * (`awaitingRequestAfterRestart`) and in the end the task channel sends
 * (`reason: 'restart'`).
 */

import { RocketRideClient } from '../src/client/client';
import { TASK_STATE } from '../src/client/types/task';
import type { TASK_STATUS } from '../src/client/types/task';
import type { TaskEvent } from '../src/client/types/events';
import { describe, it, expect } from '@jest/globals';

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

describe('restart() sends the environment use() sends', () => {
	it('sends the client ROCKETRIDE_* values with the per-call env on top', async () => {
		const { client, sent } = recordingClient();

		await client.restart({ token: CONTROL_ID, projectId: 'docBrain', source: 'webhook_1', pipeline: PIPELINE, env: { ROCKETRIDE_MODEL: 'large' } });

		expect(sent[0].command).toBe('restart');
		expect(sent[0].arguments.env).toEqual({ ROCKETRIDE_TONE: 'dry', ROCKETRIDE_MODEL: 'large' });
	});

	it('sends what use() sends when env is omitted', async () => {
		const { client, sent } = recordingClient();

		await client.use({ pipeline: PIPELINE });
		await client.restart({ token: CONTROL_ID, projectId: 'docBrain', source: 'webhook_1', pipeline: PIPELINE });

		expect(sent.map((s) => s.command)).toEqual(['execute', 'restart']);
		expect(sent[0].arguments.env).toEqual({ ROCKETRIDE_TONE: 'dry', ROCKETRIDE_MODEL: 'small' });
		expect(sent[1].arguments.env).toEqual(sent[0].arguments.env);
	});

	it('sends only an explicit env on a team restart', async () => {
		const { client, sent } = recordingClient();

		await client.restart({ token: CONTROL_ID, projectId: 'docBrain', source: 'webhook_1', pipeline: PIPELINE, teamId: 'team-1' });
		await client.restart({ token: CONTROL_ID, projectId: 'docBrain', source: 'webhook_1', pipeline: PIPELINE, teamId: 'team-1', env: { ROCKETRIDE_MODEL: 'large' } });

		expect(sent[0].arguments.teamId).toBe('team-1');
		expect(sent[0].arguments).not.toHaveProperty('env');
		expect(sent[1].arguments.env).toEqual({ ROCKETRIDE_MODEL: 'large' });
	});

	it('resolves to nothing: the control keeps its id', async () => {
		const { client } = recordingClient();

		const result = await client.restart({ token: CONTROL_ID, projectId: 'docBrain', source: 'webhook_1', pipeline: PIPELINE });

		expect(result).toBeUndefined();
	});
});

describe('submit() sends the environment use() sends', () => {
	it('sends the client ROCKETRIDE_* values with the per-call env on top on a spec call', async () => {
		const { client, sent } = recordingClient();

		await client.use({ pipeline: PIPELINE, env: { ROCKETRIDE_MODEL: 'large' } });
		await client.submit({ pipeline: PIPELINE, data: 'x', env: { ROCKETRIDE_MODEL: 'large' } });

		expect(sent.map((s) => s.command)).toEqual(['execute', 'rrext_submit']);
		expect(sent[1].arguments.env).toEqual({ ROCKETRIDE_TONE: 'dry', ROCKETRIDE_MODEL: 'large' });
		expect(sent[1].arguments.env).toEqual(sent[0].arguments.env);
	});

	it('sends only an explicit env on a name call', async () => {
		const { client, sent } = recordingClient();

		await client.submit({ name: 'acme.docBrain', data: 'x' });
		await client.submit({ name: 'acme.docBrain', data: 'x', env: { ROCKETRIDE_MODEL: 'large' } });

		expect(sent[0].arguments).not.toHaveProperty('env');
		expect(sent[1].arguments.env).toEqual({ ROCKETRIDE_MODEL: 'large' });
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

	it('types the end the task channel sends with its reason', () => {
		// The lifecycle body the server sends: an end, saying a restart moved the control
		const ended: TaskEvent = { action: 'end', name: 'webhook_1', projectId: 'docBrain', source: 'webhook_1', reason: 'restart' };

		expect(ended.action === 'end' ? ended.reason : undefined).toBe('restart');
	});
});
