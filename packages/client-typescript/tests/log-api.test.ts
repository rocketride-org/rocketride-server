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

import { describe, expect, it, jest } from '@jest/globals';
import { LogApi } from '../src/client/log';
import type { RocketRideClient } from '../src/client/client';

describe('LogApi wire argument allowlisting', () => {
	function makeLogApi() {
		const call = jest.fn<(...args: unknown[]) => Promise<unknown>>(async () => ({}));
		const client = { call } as unknown as RocketRideClient;
		return { log: new LogApi(client), call };
	}

	it('prevents extra keys on stream from overwriting subcommand in chapters()', async () => {
		const { log, call } = makeLogApi();
		await log.chapters({
			projectId: 'p1',
			source: 's1',
			subcommand: 'delete',
			all: true,
			owner: '=user/u1',
			runKind: 'deploy',
			version: null,
		} as never);

		expect(call).toHaveBeenCalledWith('rrext_log', {
			subcommand: 'chapters',
			projectId: 'p1',
			source: 's1',
			owner: '=user/u1',
			runKind: 'deploy',
		});
	});

	it('prevents extra keys on stream and params from overwriting subcommand in read()', async () => {
		const { log, call } = makeLogApi();
		await log.read(
			{ projectId: 'p1', source: 's1', teamId: 't1', subcommand: 'delete', all: true } as never,
			{ fromSeq: 5, cursor: null, subcommand: 'delete', all: true } as never
		);

		expect(call).toHaveBeenCalledWith('rrext_log', {
			subcommand: 'read',
			projectId: 'p1',
			source: 's1',
			teamId: 't1',
			fromSeq: 5,
		});
	});

	it('handles null params safely in read() and segment()', async () => {
		const { log, call } = makeLogApi();
		await log.read({ projectId: 'p1', source: 's1' }, null as never);
		await log.segment({ projectId: 'p1', source: 's1' }, 2, null as never);

		expect(call).toHaveBeenNthCalledWith(1, 'rrext_log', {
			subcommand: 'read',
			projectId: 'p1',
			source: 's1',
		});
		expect(call).toHaveBeenNthCalledWith(2, 'rrext_log', {
			subcommand: 'segment',
			projectId: 'p1',
			source: 's1',
			segment: 2,
		});
	});

	it('prevents extra keys from overwriting subcommand or segment in segment()', async () => {
		const { log, call } = makeLogApi();
		await log.segment(
			{ projectId: 'p1', source: 's1', runKind: 'deploy', subcommand: 'delete', all: true } as never,
			0,
			{ offset: 128, maxBytes: 4096, segment: 999999, subcommand: 'delete', all: true } as never
		);

		expect(call).toHaveBeenCalledWith('rrext_log', {
			subcommand: 'segment',
			projectId: 'p1',
			source: 's1',
			runKind: 'deploy',
			segment: 0,
			offset: 128,
			maxBytes: 4096,
		});
	});

	it('prevents extra keys on stream or options from overwriting subcommand in delete()', async () => {
		const { log, call } = makeLogApi();
		await log.delete(
			{ projectId: 'p1', source: 's1', version: 2, subcommand: 'chapters' } as never,
			{ all: true, subcommand: 'chapters', teamId: 'evil' } as never
		);

		expect(call).toHaveBeenCalledWith('rrext_log', {
			subcommand: 'delete',
			projectId: 'p1',
			source: 's1',
			version: 2,
			all: true,
		});
	});

	it('preserves invalid scope values in delete() so the server rejects them', async () => {
		const { log, call } = makeLogApi();
		await log.delete(
			{ projectId: 'p1', source: 's1', owner: 0, teamId: false, runKind: 'Deploy' } as never,
			{ all: true }
		);
		await log.delete(
			{ projectId: 'p1', source: 's1', runKind: '' } as never,
			{ all: true }
		);

		expect(call).toHaveBeenNthCalledWith(1, 'rrext_log', {
			subcommand: 'delete',
			projectId: 'p1',
			source: 's1',
			owner: 0,
			teamId: false,
			runKind: 'Deploy',
			all: true,
		});
		expect(call).toHaveBeenNthCalledWith(2, 'rrext_log', {
			subcommand: 'delete',
			projectId: 'p1',
			source: 's1',
			runKind: '',
			all: true,
		});
	});
});
