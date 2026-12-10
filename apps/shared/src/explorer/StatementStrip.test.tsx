// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer statement strip — one button per statement, labelled by the app,
 * with only statements that produced a result selectable.
 */

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { StatementStrip } from './StatementStrip';
import type { StatementStripRun } from './StatementStrip';

const label = (run: StatementStripRun) => `#${run.index + 1} ${run.outcome}`;
const noop = () => undefined;

describe('StatementStrip', () => {
	it('draws nothing for a batch of one', () => {
		assert.equal(renderToStaticMarkup(<StatementStrip runs={[{ index: 0, outcome: 'rows' }]} selected={null} onSelect={noop} formatLabel={label} />), '');
	});

	it('labels each statement with the app wording and disables the ones with no result', () => {
		const runs: StatementStripRun[] = [
			{ index: 0, outcome: 'rows', startLine: 1, endLine: 1 },
			{ index: 1, outcome: 'skipped', startLine: 2, endLine: 4 },
			{ index: 2, outcome: 'abandoned' },
		];
		assert.equal(
			renderToStaticMarkup(<StatementStrip runs={runs} selected={0} onSelect={noop} formatLabel={label} />),
			'<ul style="display:flex;flex-wrap:wrap;align-items:center;gap:6px;list-style:none;margin:0;padding:0" role="list" aria-label="Statements in the last run">' +
				'<li style="display:flex;align-items:center"><button type="button" title="Show the result of statement 1 (line 1)."><span style="margin-right:6px"><span data-variant="success">rows</span></span>#1 rows</button></li>' +
				'<li style="display:flex;align-items:center"><button type="button" title="Not run (lines 2–4): an earlier statement failed." disabled=""><span style="margin-right:6px"><span data-variant="muted">not run</span></span>#2 skipped</button></li>' +
				'<li style="display:flex;align-items:center"><button type="button" title="Abandoned: this tool stopped waiting; the database may still be running it." disabled=""><span style="margin-right:6px"><span data-variant="muted">abandoned</span></span>#3 abandoned</button></li>' +
				'</ul>',
		);
	});
});
