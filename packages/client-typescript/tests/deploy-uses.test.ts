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
 * `client.deploy.uses`, the check before a publish, against a stubbed client: no server (the Python twin is
 * `test_deploy_uses.py`). A pipeline version and a pipeline body are asked on the generic rail door with the
 * target as `teamId`; an app version on the app door with the target as `target`. The answer comes back as
 * the server gives it.
 */

import { describe, expect, it, jest } from '@jest/globals';
import { DeployApi } from '../src/client/deploy';
import type { RocketRideClient } from '../src/client/client';

/** What the server answers: what the version uses, and what the audience lacks with the reason. */
const ANSWER = {
	uses: [{ node: 'llm_1', title: 'Writer', provider: 'rocketride.llm_anthropic', type: 'anthropic', label: 'Anthropic', name: 'Claude', settings: {}, platformNode: true }],
	unavailable: [{ node: 'llm_1', title: 'Writer', provider: 'rocketride.llm_anthropic', type: 'anthropic', label: 'Anthropic', name: 'Claude', settings: {}, platformNode: true, reason: 'connection_disabled' }],
};

/** The check, looked up by name: the case runs whether or not the client has it, and fails on what it sent. */
type Check = { uses?: (target: string, of: Record<string, unknown>) => Promise<unknown> };

/**
 * Ask the check through a stubbed client.
 *
 * @param target - The audience the publish would go to.
 * @param of - The version or the pipeline asked about.
 * @returns What it answered and the calls it made.
 */
async function ask(target: string, of: Record<string, unknown>): Promise<{ answer: unknown; calls: unknown[][] }> {
	const call = jest.fn(async (..._args: unknown[]) => ANSWER);
	const api = new DeployApi({ call } as unknown as RocketRideClient) as unknown as Check;
	const answer = await api.uses?.(target, of);
	return { answer, calls: call.mock.calls };
}

describe('client.deploy.uses', () => {
	it('asks of a pipeline version on the generic rail door', async () => {
		const { answer, calls } = await ask('@Development', { projectId: 'docBrain', version: 3 });
		expect(calls).toEqual([['rrext_deploy', { subcommand: 'uses', teamId: '@Development', projectId: 'docBrain', version: 3 }]]);
		expect(answer).toEqual(ANSWER);
	});

	it('asks of a working copy by its body', async () => {
		const pipeline = { project_id: 'docBrain', components: [] };
		const { calls } = await ask('@me', { pipeline });
		expect(calls).toEqual([['rrext_deploy', { subcommand: 'uses', teamId: '@me', pipeline }]]);
	});

	it('asks of an app version on the app door', async () => {
		const { answer, calls } = await ask('@org', { appId: 'acme.reports', version: 2 });
		expect(calls).toEqual([['rrext_deploy_app', { subcommand: 'uses', target: '@org', appId: 'acme.reports', version: 2 }]]);
		expect(answer).toEqual(ANSWER);
	});
});
