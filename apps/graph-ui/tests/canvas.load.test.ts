// =============================================================================
// MIT License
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
// CANVAS CHUNK — a failed load is tried again on retry
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { Suspense, createElement } from 'react';
import type { ComponentType } from 'react';
import { renderToString } from 'react-dom/server';
import { retryableLazy } from '../src/components/retryableLazy';

const Canvas: ComponentType = () => createElement('p', null, 'canvas');
const settle = (): Promise<void> => new Promise((done) => setImmediate(done));

describe('canvas chunk', () => {
	it('loads again after a failure once retried', async () => {
		let calls = 0;
		const chunk = retryableLazy((): Promise<{ default: ComponentType }> => (++calls === 1 ? Promise.reject(new Error('chunk failed')) : Promise.resolve({ default: Canvas })));
		const render = (): string => renderToString(createElement(Suspense, { fallback: 'loading' }, createElement(chunk.get())));
		render();
		await settle();
		// The server renderer reports the error inside the Suspense boundary.
		assert.match(render(), /chunk failed/);
		chunk.retry();
		render();
		await settle();
		assert.match(render(), /canvas/);
		assert.equal(calls, 2, 'a retry loads the chunk once');
	});
});
