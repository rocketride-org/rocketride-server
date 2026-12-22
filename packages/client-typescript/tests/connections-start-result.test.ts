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
 * The start, use and submit results name the connection each node of the run
 * uses: its id, its name and whose it is; a credential type's standard name is
 * null when its label holds no name. A type test: the file compiles only when
 * the types take those shapes.
 */

import { describe, it, expect } from '@jest/globals';
import type { CredentialTypeInfo, RocketRideClient, SUBMIT_RESULT } from '../src/client/index';

/** What `use()` resolves to. */
type StartResult = Awaited<ReturnType<RocketRideClient['use']>>;

describe('the start result names the connection each node uses', () => {
	it('submit carries id, name and level per node', () => {
		const result: SUBMIT_RESULT = { token: 'tk', resolved: '@me', engineKey: 'k', converged: 'started', ignored: [], credentials: { llm_1: { id: 'row-1', name: 'Anthropic', level: 'org' } } };
		const used: { id: string; name: string; level: 'user' | 'team' | 'org' } | undefined = result.credentials?.llm_1;
		expect(used).toEqual({ id: 'row-1', name: 'Anthropic', level: 'org' });
	});

	it('use carries id, name and level per node', () => {
		const result: StartResult = { token: 'tk', credentials: { db_1: { id: 'row-2', name: 'Sales DB', level: 'team' } } };
		const used: { id: string; name: string; level: 'user' | 'team' | 'org' } | undefined = result.credentials?.db_1;
		expect(used).toEqual({ id: 'row-2', name: 'Sales DB', level: 'team' });
	});
});

describe('a credential type', () => {
	it('names its standard name, or null when its label holds no name', () => {
		const none: CredentialTypeInfo = { type: 'odd', label: '()', standardName: null, description: '', fields: [] };
		expect(none.standardName).toBeNull();
	});
});
