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
import { ConsentApi } from '../src/client/consent';
import { RocketRideClient } from '../src/client/client';
import type { ConsentQuestion, ConsentRecord, ConsentUse } from '../src/client/types';
import type { DAPException } from '../src/client/exceptions';

/** The subject a question names. */
const SUBJECT = { kind: 'pipeline' as const, publisherOrgId: 'org-pub', publisher: 'pubdev', name: 'pubdev.docBrain', version: 3 };

/** One use, as an answer sends it back. */
const USE = { type: 'qdrant', name: 'Docs', connectionId: 'row-1', settings: { collection: 'docs' }, node: 'store_1', provider: 'rocketride.qdrant', platformNode: true };

/** A record, as list, answer and request answer it. */
const RECORD: ConsentRecord = {
	id: 'c1',
	state: 'granted',
	owner: { kind: 'user', id: 'user-1', name: 'Ada' },
	subject: { ...SUBJECT, publisherName: 'Pub Analytics', title: 'Doc brain agent' },
	uses: [USE],
	requestedBy: null,
	answeredBy: 'user-1',
	createdAt: '2026-12-20T10:00:00Z',
	updatedAt: '2026-12-20T10:00:00Z',
};

function fakeClient(body: unknown) {
	return { call: jest.fn(async () => body) } as any;
}

describe('ConsentApi', () => {
	it('answer sends the subject, the scope and the uses, and returns the grants and the refused', async () => {
		const client = fakeClient({ grants: [RECORD], refused: [] });
		expect(await new ConsentApi(client).answer({ subject: SUBJECT, uses: [USE], scope: 'publisher' })).toEqual({ grants: [RECORD], refused: [] });
		expect(client.call).toHaveBeenCalledWith('rrext_consent', { subcommand: 'answer', subject: SUBJECT, scope: 'publisher', uses: [USE] });
	});

	it('answer allows this agent alone unless told otherwise', async () => {
		const client = fakeClient({});
		expect(await new ConsentApi(client).answer({ subject: SUBJECT, uses: [USE] })).toEqual({ grants: [], refused: [] });
		expect(client.call).toHaveBeenCalledWith('rrext_consent', { subcommand: 'answer', subject: SUBJECT, scope: 'subject', uses: [USE] });
	});

	it('answer takes a question as it came, sending back each use the person may answer for', async () => {
		const question: ConsentQuestion = {
			subject: SUBJECT,
			uses: [
				{ ...USE, title: 'Docs store', label: 'Qdrant', level: 'user', answerable: true, granted: false },
				{ ...USE, connectionId: 'row-team', level: 'team', answerable: false, granted: false },
				{ ...USE, connectionId: 'row-2', level: 'user', answerable: true, granted: true },
			],
		};
		const client = fakeClient({ grants: [], refused: [] });
		await new ConsentApi(client).answer(ConsentApi.answerFor(question));
		expect(client.call).toHaveBeenCalledWith('rrext_consent', {
			subcommand: 'answer',
			subject: SUBJECT,
			scope: 'subject',
			uses: [{ type: 'qdrant', name: 'Docs', connectionId: 'row-1', settings: { collection: 'docs' }, node: 'store_1', title: 'Docs store', label: 'Qdrant', provider: 'rocketride.qdrant', platformNode: true }],
		});
	});

	it('answerFor sends back the code of a node that is not a platform node, which the answer covers alone', () => {
		const custom = { ...USE, provider: 'acme.store', platformNode: false, nodeVersion: 2, nodeSha256: 'a'.repeat(64) };
		const question: ConsentQuestion = { subject: SUBJECT, uses: [{ ...custom, level: 'user', answerable: true, granted: false }] };
		const [use] = ConsentApi.answerFor(question).uses;
		expect([use.nodeVersion, use.nodeSha256]).toEqual([2, 'a'.repeat(64)]);
	});

	it('request sends the subject and the uses for an admin, and returns the waiting requests and the refused', async () => {
		const waiting: ConsentRecord = { ...RECORD, state: 'waiting', requestedBy: 'user-1', requestedByName: 'Ada Lovelace', answeredBy: null };
		const client = fakeClient({ requests: [waiting], refused: [] });
		expect(await new ConsentApi(client).request({ subject: SUBJECT, uses: [USE] })).toEqual({ requests: [waiting], refused: [] });
		expect(client.call).toHaveBeenCalledWith('rrext_consent', { subcommand: 'request', subject: SUBJECT, uses: [USE] });
	});

	it('list returns the grants and the waiting requests, each empty when the server sends none', async () => {
		const client = fakeClient({ grants: [RECORD] });
		expect(await new ConsentApi(client).list()).toEqual({ grants: [RECORD], requests: [] });
		expect(client.call).toHaveBeenCalledWith('rrext_consent', { subcommand: 'list' });
	});

	it('revoke and refuse send the record', async () => {
		const client = fakeClient({ id: 'c1', revoked: true });
		await new ConsentApi(client).revoke('c1');
		expect(client.call).toHaveBeenCalledWith('rrext_consent', { subcommand: 'revoke', id: 'c1' });
		await new ConsentApi(client).refuse('c2');
		expect(client.call).toHaveBeenCalledWith('rrext_consent', { subcommand: 'refuse', id: 'c2' });
	});

	it('revoke returns how many live runs the revoke ended', async () => {
		const client = fakeClient({ id: 'c1', revoked: true, ended: 1 });
		expect(await new ConsentApi(client).revoke('c1')).toEqual({ id: 'c1', revoked: true, ended: 1 });
	});

	it('is the client namespace client.consent', () => {
		const client = Object.create(RocketRideClient.prototype) as RocketRideClient;
		expect(client.consent).toBeInstanceOf(ConsentApi);
		expect(client.consent).toBe(client.consent);
	});

	it('types a use that now wants more with the settings granted before', () => {
		const use: ConsentUse = { ...USE, settings: { collection: 'payroll' }, level: 'user', answerable: true, granted: false, grantedSettings: { collection: 'docs' } };
		expect(use.grantedSettings).toEqual({ collection: 'docs' });
	});

	it('types the question a refusal carries', () => {
		const question: ConsentQuestion | undefined = ({ consent: undefined } as unknown as DAPException).consent;
		expect(question).toBeUndefined();
	});
});
