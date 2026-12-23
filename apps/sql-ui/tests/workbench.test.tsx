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
// WORKBENCH — what its components draw, as markup
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import type { SqlEndpoint } from '../src/connect';
import CellInspector from '../src/components/CellInspector';
import HistoryPanel from '../src/components/HistoryPanel';
import { attachPrefs } from '../src/history/historyStore';
import { SqlPageNavProvider } from '../src/pageNav';
import type { SqlPageNav } from '../src/pageNav';
import { SqlEnvProvider } from '../src/sqlEnv';
import type { SqlEnv } from '../src/sqlEnv';
import DiagramView from '../src/views/DiagramView';

describe('DiagramView', () => {
	it('gives the canvas a definite height, which its block parent does not', () => {
		const html = renderToStaticMarkup(
			<SqlEnvProvider value={{ ready: false } as SqlEnv}>
				<DiagramView endpoint={{ key: 'k', nodeName: 'db' } as SqlEndpoint} />
			</SqlEnvProvider>,
		);
		const root = /^<div style="([^"]*)"/.exec(html)?.[1] ?? '';
		assert.ok(root.split(';').includes('height:100%'), root);
	});
});

describe('CellInspector', () => {
	it('lists only the columns the row came back with', () => {
		// The grid adds a previous statement's columns to the row as undefined
		const row = { aaa: 1, note: null, bbb: undefined, ccc: undefined };
		const html = renderToStaticMarkup(<CellInspector open row={row} rowNumber={1} rowCount={1} subtitle="" onClose={() => undefined} />);
		assert.deepEqual([...html.matchAll(/<section aria-label="([^"]*)"/g)].map((m) => m[1]), ['aaa', 'note']);
	});
});

describe('HistoryPanel', () => {
	it('titles an entry by its SQL, not by the comment above it', () => {
		const stored = { titled: [{ id: 't', sql: '-- note\nSELECT 1 AS aaa', at: 1 }] };
		const detach = attachPrefs({ getPref: (key: string) => (key === 'sql.history' ? stored : undefined), setPref: () => undefined } as Parameters<typeof attachPrefs>[0]);
		const html = renderToStaticMarkup(
			<SqlPageNavProvider value={{} as SqlPageNav}>
				<HistoryPanel endpoint={{ key: 'titled', nodeName: 'db' } as SqlEndpoint} open onClose={() => undefined} onLoadIntoEditor={() => undefined} onRerun={() => undefined} />
			</SqlPageNavProvider>,
		);
		detach();
		assert.match(html, />SELECT 1 AS aaa<\/span>/);
		assert.doesNotMatch(html, /-- note/);
	});
});
