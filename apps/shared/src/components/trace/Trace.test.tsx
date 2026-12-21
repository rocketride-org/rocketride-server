// MIT License
// Copyright (c) 2026 Aparavi Software AG

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import Trace from './Trace';
import { TraceCallNode } from './TraceDetail';
import type { TraceRow } from './types';

const call: TraceRow = {
	id: 1,
	docId: 1,
	completed: true,
	lane: 'tool',
	filterName: 'tool_python',
	depth: 0,
	timestamp: 1000,
	endTimestamp: 1250,
	objectName: 'request',
};
const noop = () => {};

for (const [label, outcome, display] of [
	['failed result without error text', { result: 'error' }, 'ERROR'],
	['error text without a result', { error: 'missing leave event' }, 'ERROR'],
	['successful result', { result: 'continue' }, '0.25s'],
] as const) {
	const row = { ...call, ...outcome };
	test(`request summary shows ${display} for ${label}`, () => {
		const html = renderToStaticMarkup(<Trace rows={[row]} />);
		assert.ok(html.includes(`>${display}</span>`));
	});

	test(`collapsed call shows ${display} for ${label}`, () => {
		const html = renderToStaticMarkup(<TraceCallNode node={{ row, children: [], parent: null }} expandedNodes={new Set()} moreRevealed={new Map()} onToggleExpand={noop} onExpandAll={noop} onCollapseAll={noop} onRevealMore={noop} />);
		assert.ok(html.includes(`>${display}</span>`));
	});
}
