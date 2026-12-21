// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import type { InboxLine } from 'rocketride';
import { shallow } from '../../util/testShallow';
import { BellPanel } from './BellPanel';

const out: InboxLine = { key: 'tokens', kind: 'tokens', at: 200, state: 'out', paid: false, workspace: 'W' };
const added: InboxLine = { key: 'team_added:=team/t1:p1', kind: 'team_added', at: 100, app: { id: 'p1', name: 'Sample app' }, team: { id: 't1', name: 'Team A', whole: false } };

/** Every piece of text the panel draws for these lines, joined. */
function text(lines: InboxLine[]): string {
	const found: string[] = [];
	const walk = (node: React.ReactNode): void =>
		React.Children.forEach(node, (c) => {
			if (typeof c === 'string' || typeof c === 'number') found.push(String(c));
			else if (React.isValidElement(c)) walk((c.props as { children?: React.ReactNode }).children);
		});
	walk(shallow(BellPanel, { lines, onLine: () => undefined }).render());
	return found.join('|');
}

test('a section heading shows only when the section has lines; no lines is all caught up', () => {
	const cases: Array<[InboxLine[], boolean, boolean, boolean]> = [
		// lines, caught up, Waiting on you, Earlier
		[[], true, false, false],
		[[added], false, false, true],
		[[out], false, true, false],
	];
	for (const [lines, caughtUp, waiting, earlier] of cases) {
		const t = text(lines);
		assert.equal(t.includes('caught up'), caughtUp, t);
		assert.equal(t.includes('Waiting on you'), waiting, t);
		assert.equal(t.includes('Earlier'), earlier, t);
	}
	const both = text([added, out]);
	assert.ok(both.indexOf('Waiting on you') < both.indexOf('Earlier'));
});
