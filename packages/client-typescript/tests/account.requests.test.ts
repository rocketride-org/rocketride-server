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

import { describe, it, expect, jest } from '@jest/globals';
import { AccountApi } from '../src/client/account';

const record = {
	id: 'req-1',
	orgId: 'org-1',
	userId: 'user-1',
	displayName: 'Member One',
	appId: 'pub.paid',
	appName: 'Paid App',
	teamId: 'team-a',
	teamName: 'Team A',
	status: 'open',
	subscribed: false,
	createdAt: '2026-12-20T10:00:00Z',
	answeredAt: null,
};

function fakeClient(reply: unknown) {
	return { call: jest.fn(async () => reply) } as any;
}

describe('AccountApi app requests', () => {
	it('askForApp sends request_ask and returns the request', async () => {
		const client = fakeClient({ request: record });
		const result = await new AccountApi(client).askForApp('org-1', 'pub.paid');
		expect(client.call).toHaveBeenCalledWith('rrext_account_members', { subcommand: 'request_ask', orgId: 'org-1', appId: 'pub.paid' });
		expect(result).toEqual(record);
	});

	it('cancelAppRequest sends request_cancel and resolves to undefined', async () => {
		const client = fakeClient({ cancelled: true });
		const result = await new AccountApi(client).cancelAppRequest('org-1', 'req-1');
		expect(client.call).toHaveBeenCalledWith('rrext_account_members', { subcommand: 'request_cancel', orgId: 'org-1', requestId: 'req-1' });
		expect(result).toBeUndefined();
	});

	it('listMyAppRequests sends request_list_mine and returns the requests', async () => {
		const client = fakeClient({ requests: [record] });
		const result = await new AccountApi(client).listMyAppRequests('org-1');
		expect(client.call).toHaveBeenCalledWith('rrext_account_members', { subcommand: 'request_list_mine', orgId: 'org-1' });
		expect(result).toEqual([record]);
	});

	it('listMyAppRequests answers an empty list when the reply has none', async () => {
		const result = await new AccountApi(fakeClient({})).listMyAppRequests('org-1');
		expect(result).toEqual([]);
	});

	it('listAppRequests sends request_list and returns the requests', async () => {
		const client = fakeClient({ requests: [record] });
		const result = await new AccountApi(client).listAppRequests('org-1');
		expect(client.call).toHaveBeenCalledWith('rrext_account_members', { subcommand: 'request_list', orgId: 'org-1' });
		expect(result).toEqual([record]);
	});

	it('listAppRequests answers an empty list when the reply has none', async () => {
		const result = await new AccountApi(fakeClient({})).listAppRequests('org-1');
		expect(result).toEqual([]);
	});

	it('declineAppRequest sends request_decline and returns the closed request', async () => {
		const declined = { ...record, status: 'declined', answeredAt: '2026-12-20T11:00:00Z' };
		const client = fakeClient({ request: declined });
		const result = await new AccountApi(client).declineAppRequest('org-1', 'req-1');
		expect(client.call).toHaveBeenCalledWith('rrext_account_members', { subcommand: 'request_decline', orgId: 'org-1', requestId: 'req-1' });
		expect(result).toEqual(declined);
	});
});
