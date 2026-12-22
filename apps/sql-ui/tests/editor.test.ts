// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================
// EDITOR — the database editor's save, without React
// =============================================================================
//
// What these prove: the connection type comes from the node's credentials
// block; one save runs at a time; a new record keeps one id for the editor
// session, and an edited or outdated one its own; the editor closes only
// once the write is through.
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { SavedDatabase } from '../src/connect';
import { commitThenFinish, credentialTypeOfService, runOneSave, sessionRecordId } from '../src/connect/editor';

/** A record to save. */
const RECORD: SavedDatabase = { id: 'r1', name: 'Inventory', mode: 'direct', provider: 'rocketride.db_mysql', connection: { type: 'mysql', name: 'Sales DB', level: 'user' }, database: 'sales' };

describe('the database editor\'s save', () => {
	it('reads the connection type from the node\'s credentials block', () => {
		assert.equal(credentialTypeOfService({ credentials: { type: 'mysql' } }), 'mysql');
		assert.equal(credentialTypeOfService({ credentials: {} }), undefined);
		assert.equal(credentialTypeOfService({}), undefined);
		assert.equal(credentialTypeOfService(null), undefined);
	});

	it('reports a save and closes only once its write is through; a rejected write keeps the editor open', async () => {
		const seen: string[] = [];
		const done = { onSaved: () => seen.push('saved'), onClose: () => seen.push('closed'), onError: (message: string) => seen.push(message) };
		assert.equal(await commitThenFinish(async () => undefined, RECORD, done), true);
		assert.equal(await commitThenFinish(async () => { throw new Error('the store is unavailable'); }, RECORD, done), false);
		assert.deepEqual(seen, ['saved', 'closed', 'The database could not be saved to your workspace settings: the store is unavailable']);
	});

	it('ignores a second Save while the first one waits on its write, and lets Save run again once it settles', async () => {
		const inFlight = { current: false };
		const busy: boolean[] = [];
		let release: () => void = () => undefined;
		const first = runOneSave(inFlight, (b) => busy.push(b), () => new Promise<void>((resolve) => { release = resolve; }));
		assert.equal(await runOneSave(inFlight, (b) => busy.push(b), async () => undefined), false);
		release();
		assert.equal(await first, true);
		assert.equal(await runOneSave(inFlight, (b) => busy.push(b), async () => { throw new Error('refused'); }).catch(() => 'threw'), 'threw');
		assert.equal(inFlight.current, false);
		assert.deepEqual(busy, [true, false, true, false]);
	});

	it('saves a new record under one id for the whole editor session, and an edited or outdated one under its own', () => {
		const held = { current: null as string | null };
		let minted = 0;
		const mint = () => `new-${++minted}`;
		assert.equal(sessionRecordId(held, undefined, mint), 'new-1');
		assert.equal(sessionRecordId(held, undefined, mint), 'new-1');
		assert.equal(sessionRecordId({ current: null }, 'o1', mint), 'o1');
		assert.equal(minted, 1);
	});
});
