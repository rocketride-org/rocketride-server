// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for the desktop's first-use answer (R356): the answer is
 * recorded before any desktop write settles, so the question never comes
 * back; a starter app whose add failed is named in the desktop's banner,
 * with the Catalog as the way to add it; and when every add lands there is
 * no banner. Run via `./builder shell:test`.
 *
 * The runner has no DOM, and the view's first-use record needs the realm's
 * prefs hub, so the answer is driven through the view's own `startDesktop`
 * (what its `answer` calls) and the notice through `StarterAddsNotice` (what
 * it renders), called as functions and their trees walked.
 */

import assert from 'node:assert/strict';
import test, { afterEach, mock } from 'node:test';
import type React from 'react';
import { Banner } from '../../components/banner/Banner';
import { Button } from '../../components/button/Button';
import type { FirstUseMode } from '../../components/workspace/firstUse';
import { find } from '../../util/testShallow';
import { StarterAddsNotice, startDesktop } from './DesktopView';
import { SIGNUP_DESKTOP, START_APP_NAMES, START_APPS } from './firstUseApps';
import type { DesktopAdapter } from './types';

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

test('a failed removal is not a failed starter add', async () => {
	mock.method(console, 'log', () => {});
	// The untouched sign-up desktop: a "user" answer takes the builder off
	const adapter: DesktopAdapter = { addApp: () => Promise.resolve(), removeApp: () => Promise.reject(new Error('busy')) };
	const record = freshRecord();
	assert.deepEqual(await startDesktop('user', [...SIGNUP_DESKTOP], adapter, record.setMode), []);
	assert.equal(record.mode, 'user');
});
