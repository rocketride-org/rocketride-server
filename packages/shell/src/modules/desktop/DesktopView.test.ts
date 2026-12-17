// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for the desktop's first-use answer: the answer is
 * recorded before any desktop write settles, so the question never comes
 * back; a starter app whose add failed is named in the desktop's banner,
 * with the Catalog as the way to add it; and when every add lands there is
 * no banner. Run via `./builder shell:test`.
 *
 * The runner has no DOM, and the view's first-use record needs the realm's
 * prefs hub, so the answer is driven through the view's own `startDesktop`
 * (what its `answer` calls) and the notice through `StarterAddsNotice` (what
 * it renders), called as functions and their trees walked.
 *
 * The content a host passes above the apps is checked on the view itself,
 * drawn by the shallow render: it sits above the grid with or without the
 * header and on an empty desktop, and absent it draws nothing.
 */

import assert from 'node:assert/strict';
import test, { afterEach, mock } from 'node:test';
import React, { Children, createElement, Fragment, isValidElement } from 'react';
import { Banner } from '../../components/banner/Banner';
import { Button } from '../../components/button/Button';
import type { FirstUseMode } from '../../components/workspace/firstUse';
import { ConnectionManager } from '../../connection/connection';
import { find, shallow } from '../../util/testShallow';
import { createShellDesktopAdapter } from './adapter';
import { DesktopView, StarterAddsNotice, startDesktop, starterAddsMessage } from './DesktopView';
import { SIGNUP_DESKTOP, START_APP_NAMES, START_APPS } from './firstUseApps';
import type { DesktopAdapter, DesktopViewProps } from './types';

// =============================================================================
// HELPERS
// =============================================================================

/** An element's props, read loosely (the test calls what the notice wired). */
type AnyProps = Record<string, any>;

/** A first-use record as the view holds it: the answer, and how often it was written. */
interface IRecord {
	mode: FirstUseMode | undefined;
	writes: number;
	setMode: (mode: FirstUseMode) => void;
}

/**
 * A fresh first-use record with no answer yet.
 *
 * @returns The record.
 */
function freshRecord(): IRecord {
	const record: IRecord = {
		mode: undefined,
		writes: 0,
		setMode: (mode) => {
			record.mode = mode;
			record.writes++;
		},
	};
	return record;
}

/**
 * Whether the view would ask the question again (DesktopView's `asking`,
 * with the record ready and a host app known).
 *
 * @param record - The record.
 * @returns True when the question shows.
 */
const asks = (record: IRecord): boolean => !record.mode;

/**
 * The text of the notice's message row.
 *
 * @param tree - The notice.
 * @returns Its message.
 */
function noticeText(tree: React.ReactElement): string {
	const span = find(tree, (element) => element.type === 'span');
	assert.ok(span, 'no message in the notice');
	return String((span.props as AnyProps).children);
}

// The failure tests silence the view's log; put console back after each
afterEach(() => mock.restoreAll());

// =============================================================================
// TESTS
// =============================================================================

test('the answer is recorded before any add settles', async () => {
	// Before R356 the adds were sent first and the answer written after them,
	// and nothing waited on the adds: there was no startDesktop to call
	const order: string[] = [];
	const releases: Array<() => void> = [];
	const adapter: DesktopAdapter = {
		addApp: (id) => {
			order.push(`add ${id}`);
			return new Promise<void>((resolve) => releases.push(resolve));
		},
	};
	const record = freshRecord();
	const done = startDesktop('builder', [], adapter, (mode) => {
		order.push(`mode ${mode}`);
		record.setMode(mode);
	});

	// Recorded first, synchronously, then every add sent
	assert.deepEqual(order, ['mode builder', ...START_APPS.builder.map((id) => `add ${id}`)]);
	assert.equal(record.mode, 'builder');
	assert.equal(asks(record), false);

	// Nothing has settled yet, and the answer stands meanwhile
	let settled = false;
	void done.then(() => {
		settled = true;
	});
	await new Promise((resolve) => setImmediate(resolve));
	assert.equal(settled, false);

	for (const release of releases) release();
	assert.deepEqual(await done, []);
	assert.equal(record.writes, 1);
});

test('a rejected add is named in the banner; the answer stays recorded and the question does not return', async () => {
	// Before R356 the add's failure was swallowed and the view showed nothing
	mock.method(console, 'log', () => {});
	const refused = START_APPS.builder[START_APPS.builder.length - 1];
	const adapter: DesktopAdapter = {
		addApp: (id) => (id === refused ? Promise.reject(new Error('refused')) : Promise.resolve()),
	};
	const record = freshRecord();

	const failed = await startDesktop('builder', [], adapter, record.setMode);
	assert.deepEqual(failed, [refused]);
	assert.equal(record.mode, 'builder');
	assert.equal(record.writes, 1);
	assert.equal(asks(record), false);

	// The desktop's notice: the shell's Banner, naming the app and the Catalog
	let dismissed = 0;
	const tree = StarterAddsNotice({ failed, onDismiss: () => dismissed++ });
	assert.ok(tree, 'no notice for a failed add');
	assert.ok(
		find(tree, (element) => element.type === Banner),
		'the notice is not the shell Banner'
	);
	// By the app's name, never its id (Status's review of PR 4, R-e)
	const text = noticeText(tree);
	assert.ok(text.includes(START_APP_NAMES[refused]), `the notice does not name ${START_APP_NAMES[refused]}: ${text}`);
	assert.ok(!text.includes(refused), `the notice shows the id ${refused}: ${text}`);
	assert.ok(text.includes('Catalog'), `the notice does not point at the Catalog: ${text}`);

	// It is dismissible, through the shell's Button
	const dismiss = find(tree, (element) => element.type === Button && (element.props as AnyProps).children === 'Dismiss');
	assert.ok(dismiss, 'no Dismiss');
	(dismiss.props as AnyProps).onClick();
	assert.equal(dismissed, 1);
});

test('an add that throws synchronously is a failed add too', async () => {
	// A host adapter may be a plain function: its throw must not escape the answer
	mock.method(console, 'log', () => {});
	const adapter: DesktopAdapter = {
		addApp: () => {
			throw new Error('no such app');
		},
	};
	const record = freshRecord();
	assert.deepEqual(await startDesktop('user', [], adapter, record.setMode), [...START_APPS.user]);
	assert.equal(record.mode, 'user');
});

test('every add landing shows no banner', async () => {
	// Before R356 there was neither the result nor the notice to check
	const adapter: DesktopAdapter = { addApp: () => Promise.resolve(), removeApp: () => Promise.resolve() };
	const record = freshRecord();
	const failed = await startDesktop('builder', [], adapter, record.setMode);
	assert.deepEqual(failed, []);
	assert.equal(StarterAddsNotice({ failed, onDismiss: () => {} }), null);
});

test('with no connection, the shell adapter fails every starter add and the banner names them all', async () => {
	// Status's review of PR 4 (R-e): the shell's own adapter resolved an add it
	// could not send, so the answer reported every add as landed and no banner showed
	mock.method(console, 'log', () => {});
	mock.method(ConnectionManager.getInstance(), 'getClient', () => null);
	const record = freshRecord();
	const failed = await startDesktop('builder', [], createShellDesktopAdapter(), record.setMode);
	assert.deepEqual(failed, [...START_APPS.builder]);
	assert.equal(record.mode, 'builder');

	const tree = StarterAddsNotice({ failed, onDismiss: () => {} });
	assert.ok(tree, 'no notice for adds that were never sent');
	assert.equal(noticeText(tree), 'Rocket Builder and Server Monitor could not be added to your desktop. You can add them from the Catalog.');
});

test('every start app has a name for the banner', () => {
	for (const id of [...START_APPS.builder, ...START_APPS.user]) assert.ok(START_APP_NAMES[id], `no name for ${id}`);
	// one the list does not know is shown by its id rather than dropped
	assert.equal(starterAddsMessage(['acme.finance']), 'acme.finance could not be added to your desktop. You can add it from the Catalog.');
});

/** What a host passes above the cards, found in the tree by its type. */
const Plan = (): React.ReactElement => createElement('span', null, 'plan');

/**
 * The view's root column's direct children that draw something, in order.
 * The card cascade's effect looks for its keyframes in the document, so a
 * stub that already has them stands in for the page while the view draws.
 *
 * @param props - The view's props.
 * @returns Its drawn children.
 */
function drawn(props: DesktopViewProps): React.ReactElement[] {
	Reflect.set(globalThis, 'document', { getElementById: () => ({}) });
	try {
		// The view always returns its root column, never a bare node
		const tree = shallow(DesktopView as (p: DesktopViewProps) => React.ReactElement, props).render();
		// The desktop's own content is one group inside the root (it moves beside the plan box as a whole)
		const top = Children.toArray((tree.props as AnyProps).children).filter(isValidElement);
		return top.flatMap((child) => (child.type === Fragment ? Children.toArray((child.props as AnyProps).children).filter(isValidElement) : [child]));
	} finally {
		Reflect.deleteProperty(globalThis, 'document');
	}
}

test('content passed above the apps is drawn above the grid, header or not, empty desktop or not', () => {
	for (const showHeader of [true, false]) {
		for (const apps of [[], [{ id: 'acme.one', moduleId: 'acme_one', name: 'One' }]]) {
			const children = drawn({ apps, showHeader, showQuote: false, onAddApps: () => {}, aboveApps: createElement(Plan) });
			const above = children.findIndex((child) => !!find(child, (element) => element.type === Plan));
			// The grid is the child holding the add tile
			const grid = children.findIndex((child) => !!find(child, (element) => element.type === 'button'));
			assert.ok(above >= 0, `nothing above the apps (header ${showHeader}, ${apps.length} apps)`);
			assert.ok(grid > above, `the content is not above the grid (header ${showHeader}, ${apps.length} apps)`);
		}
	}
});

test('without content above the apps, nothing extra is drawn', () => {
	const props: DesktopViewProps = { apps: [], showQuote: false, onAddApps: () => {} };
	const baseline = drawn(props);
	assert.equal(drawn({ ...props, aboveApps: createElement(Plan) }).length, baseline.length + 1);
	for (const aboveApps of [undefined, null, false]) {
		assert.equal(drawn({ ...props, aboveApps }).length, baseline.length, `${aboveApps} drew something`);
	}
});

test('a failed removal is not a failed starter add', async () => {
	mock.method(console, 'log', () => {});
	// The untouched sign-up desktop: a "user" answer takes the builder off
	const adapter: DesktopAdapter = { addApp: () => Promise.resolve(), removeApp: () => Promise.reject(new Error('busy')) };
	const record = freshRecord();
	assert.deepEqual(await startDesktop('user', [...SIGNUP_DESKTOP], adapter, record.setMode), []);
	assert.equal(record.mode, 'user');
});
