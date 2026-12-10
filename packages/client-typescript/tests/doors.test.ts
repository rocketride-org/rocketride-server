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
 * Unit tests for DoorsApi: the `rrext_doors_probe` arguments `probe` sends and the result it returns, as the Python SDK's.
 */

import { describe, it, expect, jest } from '@jest/globals';
import { DoorsApi } from '../src/client/doors';

/** A graph door's probe: reached, AGE installed, the graph missing. */
const result = {
	ok: false,
	message: 'the graph door of @org: 1 of 3 checks failed',
	results: [
		{ scope: '@org', ok: true, message: 'the database was reached' },
		{ scope: '@org', ok: true, message: 'Apache AGE is installed' },
		{ scope: '@org', ok: false, message: "AGE graph 'kb' does not exist yet in the tenant database" },
	],
};

function fakeClient(body: unknown) {
	return { call: jest.fn(async () => body) } as any;
}

describe('DoorsApi', () => {
	it('probe sends the door, the scope and the graph and returns the rows', async () => {
		const client = fakeClient(result);
		expect(await new DoorsApi(client).probe({ door: 'graph', scope: '@org', graph: 'kb' })).toEqual(result);
		expect(client.call).toHaveBeenCalledWith('rrext_doors_probe', { door: 'graph', scope: '@org', graph: 'kb' });
	});

	it("probe without a scope or graph leaves both out, so the server's default scope applies", async () => {
		const client = fakeClient({ ok: true, results: [{ scope: '@org', ok: true, message: 'reached (postgres): SELECT 1 answered' }] });
		await new DoorsApi(client).probe({ door: 'database' });
		expect(client.call).toHaveBeenCalledWith('rrext_doors_probe', { door: 'database' });
	});

	it('probe leaves a null scope out, as the Python SDK leaves None out: the server refuses scope: null', async () => {
		const client = fakeClient({ ok: true, results: [] });
		// A JavaScript caller, or one whose value came from JSON, can pass null where the type says string
		await new DoorsApi(client).probe({ door: 'database', scope: null as unknown as string });
		expect(client.call).toHaveBeenCalledWith('rrext_doors_probe', { door: 'database' });
	});

	it('probe sends an empty scope as given: the caller’s own database', async () => {
		const client = fakeClient({ ok: true, results: [] });
		await new DoorsApi(client).probe({ door: 'vector', scope: '' });
		expect(client.call).toHaveBeenCalledWith('rrext_doors_probe', { door: 'vector', scope: '' });
	});

	it('probe returns a server with no doors as unavailable', async () => {
		const client = fakeClient({ ok: false, available: false, message: 'this server runs no doors listener' });
		expect((await new DoorsApi(client).probe({ door: 'vector' })).available).toBe(false);
	});
});
