// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// node:test suite for the bell's panel: the empty state, each section's
// heading only when it has lines, and a row click. Run by `./builder shell:test`.

import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import type { InboxLine } from 'rocketride';
import { findAll, shallow } from '../../util/testShallow';
import { BellPanel } from './BellPanel';
import type { BellPanelProps } from './BellPanel';

/** An element's props, read loosely. */
type AnyProps = Record<string, any>;

const out: InboxLine = { key: 'tokens', kind: 'tokens', at: 200, state: 'out', paid: false, workspace: 'Example workspace' };
const added: InboxLine = { key: 'team_added:=team/t1:p1', kind: 'team_added', at: 100, app: { id: 'p1', name: 'Sample app' }, team: { id: 't1', name: 'Team A', whole: false } };

/**
 * Every piece of text in a tree, in order.
 *
 * @param node - The tree.
 * @returns The strings.
 */
function texts(node: React.ReactNode): string[] {
	const found: string[] = [];
	React.Children.forEach(node, (child) => {
		if (typeof child === 'string' || typeof child === 'number') found.push(String(child));
		else if (React.isValidElement(child)) found.push(...texts((child.props as AnyProps).children));
	});
	return found;
}

/**
 * Draws the panel.
 *
 * @param props - Its props.
 * @returns Its tree.
 */
function draw(props: BellPanelProps): React.ReactElement {
	return shallow(BellPanel, props).render();
}

test('no lines: all caught up', () => {
	const tree = draw({ lines: [], onLine: () => undefined });
	assert.equal((tree.props as AnyProps).role, 'dialog');
	assert.equal((tree.props as AnyProps)['aria-label'], 'Notifications');
	const words = texts(tree);
	assert.ok(words.includes('Notifications'));
	assert.ok(words.join('').includes("You're all caught up"));
	assert.ok(words.includes('New notifications show up here.'));
	assert.ok(!words.includes('Waiting on you'));
	assert.ok(!words.includes('Earlier'));
});

test('a section heading shows only when the section has lines', () => {
	const onlyEarlier = texts(draw({ lines: [added], onLine: () => undefined }));
	assert.ok(onlyEarlier.includes('Earlier'));
	assert.ok(!onlyEarlier.includes('Waiting on you'));
	assert.ok(onlyEarlier.includes('Team A added Sample app'));

	const onlyWaiting = texts(draw({ lines: [out], onLine: () => undefined }));
	assert.ok(onlyWaiting.includes('Waiting on you'));
	assert.ok(!onlyWaiting.includes('Earlier'));
	assert.ok(onlyWaiting.includes('Example workspace is out of tokens'));
	assert.ok(onlyWaiting.includes('Buy tokens or choose a plan in Settings, Billing.'));

	const both = texts(draw({ lines: [added, out], onLine: () => undefined }));
	assert.ok(both.indexOf('Waiting on you') < both.indexOf('Earlier'));
	assert.ok(!both.join('').includes("You're all caught up"));
});

test('clicking a row calls onLine with its line', () => {
	const clicked: InboxLine[] = [];
	const tree = draw({ lines: [out, added], onLine: (l) => clicked.push(l) });
	const rows = findAll(tree, (element) => element.type === 'button');
	assert.equal(rows.length, 2);
	(rows[1].props as AnyProps).onClick();
	(rows[0].props as AnyProps).onClick();
	assert.deepEqual(clicked, [added, out]);
});
