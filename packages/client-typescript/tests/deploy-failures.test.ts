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
 * `client.deploy.failures`, against a stubbed client — no server (the Python
 * twin is `test_deploy_failures.py`). The SDK verb is one DAP call on the
 * generic rail door: subcommand `failures`, the project, the version only
 * when given, and the standard list params; the server's list envelope comes
 * back as given.
 */

import { describe, expect, it, jest } from '@jest/globals';
import { DeployApi } from '../src/client/deploy';
import type { RocketRideClient } from '../src/client/client';

/** An async mock that accepts any arguments (so call assertions type-check). */
const stub = <T>(value: T) => jest.fn(async (..._args: unknown[]) => value);

const FAILURES = {
	rows: [
		{
			seq: 12,
			at: 1765000000,
			action: 'engine_failed',
			teamId: '',
			version: 3,
			actor: { userId: null, display: 'RocketRide engine', email: '' },
			data: { kind: 'failed_to_start', sentence: 'The pipeline failed to start', text: 'connection refused', repeated: 2 },
		},
	],
	total: 1,
	page: 1,
	pageSize: 50,
};

describe('client.deploy.failures', () => {
	it('is one call on the generic rail door with the version as a number', async () => {
		const call = stub(FAILURES);
		const api = new DeployApi({ call } as unknown as RocketRideClient);
		await expect(api.failures('docBrain', { version: 3 })).resolves.toEqual(FAILURES);
		expect(call).toHaveBeenCalledWith('rrext_deploy', { subcommand: 'failures', projectId: 'docBrain', version: 3 });
	});

	it('sends the version and the list params only when given', async () => {
		const call = stub(FAILURES);
		const api = new DeployApi({ call } as unknown as RocketRideClient);
		await expect(api.failures('docBrain')).resolves.toEqual(FAILURES);
		await api.failures('docBrain', { page: 2, pageSize: 25 });
		expect(call.mock.calls).toEqual([
			['rrext_deploy', { subcommand: 'failures', projectId: 'docBrain' }],
			['rrext_deploy', { subcommand: 'failures', projectId: 'docBrain', page: 2, page_size: 25 }],
		]);
	});
});
