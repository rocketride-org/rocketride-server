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

/**
 * The Tokens pane in replay: a status record served without its figures
 * (another user's record, F74) carries no `tokens` and no `advisoryUsage`,
 * and the pane then shows nothing of them, never zeros.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { SourceTokensContent } from './Tokens';

/** The pane's props as SourcePanel takes them from a replayed status body. */
function pane(status: Record<string, unknown>): string {
	const tokens = status.tokens as React.ComponentProps<typeof SourceTokensContent>['tokens'];
	const usage = status.advisoryUsage as Record<string, number> | undefined;
	return renderToStaticMarkup(<SourceTokensContent tokens={tokens} usage={usage} />);
}

test('a status served without its figures shows the empty state and no figure at all', () => {
	const html = pane({ userId: 'user-2', shared: true, state: 1 });
	assert.match(html, /data-empty="true"/);
	assert.doesNotMatch(html, /Total Tokens/);
	assert.doesNotMatch(html, /Usage \(not charged\)/);
	assert.doesNotMatch(html, />0</);
});

test('a record written before the shared stamp keeps its tokens and shows no usage section', () => {
	const html = pane({ userId: 'user-2', tokens: { cpu_utilization: 3, total: 3 } });
	assert.match(html, /Total Tokens/);
	assert.doesNotMatch(html, /Usage \(not charged\)/);
});

test('the reader’s own record shows its usage', () => {
	const html = pane({ userId: 'user-1', advisoryUsage: { 'llm.input:openai:gpt-x': 12 } });
	assert.match(html, /Usage \(not charged\)/);
	assert.doesNotMatch(html, /data-empty="true"/);
});
