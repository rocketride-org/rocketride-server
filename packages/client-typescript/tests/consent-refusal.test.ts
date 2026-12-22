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

import { describe, it, expect } from '@jest/globals';
import { DAPException } from '../src/client/exceptions';
import type { ConsentRequested, ConsentUse } from '../src/client/types';

/** A use as the server's question lists it. */
const USE = {
	node: 'store_1',
	title: 'Docs store',
	provider: 'rocketride.qdrant',
	type: 'qdrant',
	label: 'Qdrant',
	name: 'Docs',
	level: 'team',
	connectionId: 'row-team',
	settings: { collection: 'docs' },
	platformNode: true,
	pipe: 'a.pipe',
	answerable: false,
	granted: false,
};

/** The question a refusal carries. */
const CONSENT = {
	subject: { kind: 'app', publisherOrgId: 'org-pub', publisher: 'pubdev', publisherName: 'Pub Analytics', name: 'pubdev.helper', title: 'Helper app', version: 2 },
	uses: [USE, { ...USE, node: 'store_2', name: 'Mine', level: 'user', connectionId: 'row-1', answerable: true, granted: true }],
};

/** A consent refusal's packet, as the server sends it. */
function packet(consent: unknown = CONSENT): Record<string, unknown> {
	return {
		message: 'The agent needs consent to use "store_1" (qdrant: Docs (your team\'s) needs an admin\'s approval for this agent)',
		code: 'TASK_AUTH_REQUIRED',
		consent,
		missing: [{ node: 'store_1', title: 'Docs store', type: 'qdrant', label: 'Qdrant', name: 'Docs', reason: 'admin_consent_needed', level: 'team', pipe: 'a.pipe', text: "Docs (your team's) needs an admin's approval for this agent" }],
	};
}

/** The question an exception carries, read the same way whether or not its type declares it. */
function consentOf(err: DAPException): unknown {
	return (err as DAPException & { consent?: unknown }).consent;
}

describe('a consent refusal', () => {
	it('carries the question: the subject and every use with answerable and granted', () => {
		expect(consentOf(new DAPException(packet()))).toEqual(CONSENT);
	});

	it('keeps the two consent reasons and the pipeline file of each missing entry', () => {
		const [entry] = new DAPException(packet()).missing ?? [];
		expect(entry).toEqual({ node: 'store_1', title: 'Docs store', type: 'qdrant', label: 'Qdrant', name: 'Docs', reason: 'admin_consent_needed', level: 'team', pipe: 'a.pipe', text: "Docs (your team's) needs an admin's approval for this agent" });
	});

	it('names the publisher and the app as a person knows them, beside their ids', () => {
		const subject = (consentOf(new DAPException(packet())) as { subject: Record<string, unknown> }).subject;
		expect([subject.publisherName, subject.title, subject.publisherOrgId, subject.name]).toEqual(['Pub Analytics', 'Helper app', 'org-pub', 'pubdev.helper']);
	});

	it('leaves out a question that is not one, and each use that is not one', () => {
		expect(consentOf(new DAPException(packet('nope')))).toBeUndefined();
		expect(consentOf(new DAPException(packet({ uses: [] })))).toBeUndefined();
		const kept = consentOf(new DAPException(packet({ ...CONSENT, uses: [USE, { node: 'x' }, 'no'] }))) as { uses: unknown[] };
		expect(kept.uses).toEqual([USE]);
	});

	it('carries no question on any other refusal', () => {
		expect(consentOf(new DAPException({ message: 'no', code: 'TASK_AUTH_REQUIRED', missing: [] }))).toBeUndefined();
	});

	it('keeps the request that waits for a use, so a screen says it waits', () => {
		const requested: ConsentRequested = { at: '2026-12-20T09:30:00Z', of: 'team' };
		const question = consentOf(new DAPException(packet({ ...CONSENT, uses: [{ ...USE, requested }] }))) as { uses: ConsentUse[] };
		expect(question.uses[0].requested).toEqual(requested);
	});
});
