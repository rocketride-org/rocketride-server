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

const record = { id: 'req-1', appId: 'pub.paid', status: 'open' };
const inbox = { lines: [{ key: 'team_joined:team-1', kind: 'team_joined', at: 100 }] };

function fakeClient(reply: unknown) {
	return { call: jest.fn(async () => reply) } as any;
}

describe('AccountApi app requests and inbox', () => {
	it.each([
		['askForApp', ['org-1', 'pub.paid'], { request: record }, 'rrext_account_members', { subcommand: 'request_ask', orgId: 'org-1', appId: 'pub.paid' }, record],
		['cancelAppRequest', ['org-1', 'req-1'], { cancelled: true }, 'rrext_account_members', { subcommand: 'request_cancel', orgId: 'org-1', requestId: 'req-1' }, undefined],
		['listMyAppRequests', ['org-1'], { requests: [record] }, 'rrext_account_members', { subcommand: 'request_list_mine', orgId: 'org-1' }, [record]],
		['listAppRequests', ['org-1'], { requests: [record] }, 'rrext_account_members', { subcommand: 'request_list', orgId: 'org-1' }, [record]],
		['declineAppRequest', ['org-1', 'req-1'], { request: record }, 'rrext_account_members', { subcommand: 'request_decline', orgId: 'org-1', requestId: 'req-1' }, record],
		['getInbox', ['org-1'], inbox, 'rrext_account_me', { subcommand: 'inbox', orgId: 'org-1' }, inbox],
	])('%s sends its subcommand and unwraps the reply', async (method, args, reply, command, body, expected) => {
		const client = fakeClient(reply);
		const result = await (new AccountApi(client) as any)[method](...args);
		expect(client.call).toHaveBeenCalledWith(command, body);
		expect(result).toEqual(expected);
	});

	it('the request lists answer empty when the reply has none', async () => {
		const api = new AccountApi(fakeClient({}));
		expect(await api.listMyAppRequests('org-1')).toEqual([]);
		expect(await api.listAppRequests('org-1')).toEqual([]);
	});
});
