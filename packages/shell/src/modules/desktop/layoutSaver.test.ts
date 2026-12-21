// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for the Desktop layout saver (layoutSaver.ts): one write
 * in flight, the newest waiting one next with the rev the last one gave
 * back, and a refusal dropping what waits. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { createLayoutSaver, type LayoutWrite, type SaveOutcome } from './layoutSaver';

// =============================================================================
// HELPERS
// =============================================================================

/**
 * A layout named by its first group's name, so the calls can be told apart.
 *
 * @param name - The name.
 * @returns The layout.
 */
const layout = (name: string): LayoutWrite => ({ version: 1, groups: [{ id: 'mine', name, collapsed: false, apps: [] }] });

/** One call to the fake send, with its answer still to give. */
interface ICall {
	name: string;
	rev: number;
	resolve: (value: { rev: number }) => void;
	reject: (reason: Error) => void;
}

/**
 * A fake send that holds every call until the test answers it.
 *
 * @returns The send and its calls.
 */
function fakeSend() {
	const calls: ICall[] = [];
	const send = (write: LayoutWrite, rev: number) =>
		new Promise<{ rev: number }>((resolve, reject) => {
			calls.push({ name: write.groups[0].name, rev, resolve, reject });
		});
	return { send, calls };
}

/** Lets the promises settle. */
const tick = () => new Promise<void>((resolve) => setImmediate(resolve));

// =============================================================================
// TESTS
// =============================================================================

test('one write in flight; three quick saves send the first, then only the third with the rev the first gave', async () => {
	const { send, calls } = fakeSend();
	const outcomes: Array<[SaveOutcome, number | undefined]> = [];
	const saver = createLayoutSaver(send, (outcome, rev) => outcomes.push([outcome, rev]));

	saver.save(layout('one'), 4);
	saver.save(layout('two'), 4);
	saver.save(layout('three'), 4);
	assert.deepEqual(calls.map((call) => [call.name, call.rev]), [['one', 4]]);

	calls[0].resolve({ rev: 5 });
	await tick();
	assert.deepEqual(calls.map((call) => [call.name, call.rev]), [['one', 4], ['three', 5]]);
	assert.deepEqual(outcomes, [], 'not idle yet');

	calls[1].resolve({ rev: 6 });
	await tick();
	assert.deepEqual(outcomes, [['saved', 6]]);

	// idle again: the next save goes at once, with the rev it was given
	saver.save(layout('four'), 6);
	assert.deepEqual(calls.map((call) => [call.name, call.rev]).slice(2), [['four', 6]]);
});

test('a refused write calls failed and drops what was waiting', async () => {
	const { send, calls } = fakeSend();
	const outcomes: Array<[SaveOutcome, number | undefined]> = [];
	const saver = createLayoutSaver(send, (outcome, rev) => outcomes.push([outcome, rev]));

	saver.save(layout('one'), 4);
	saver.save(layout('two'), 4);
	calls[0].reject(new Error('desktop_stale'));
	await tick();
	assert.deepEqual(outcomes, [['failed', undefined]]);
	assert.equal(calls.length, 1, 'the waiting save was dropped');

	// no retry and no timer: the next save is a fresh one
	saver.save(layout('three'), 4);
	assert.deepEqual(calls.map((call) => call.name), ['one', 'three']);
});

test('a send that throws at once is a refused write', async () => {
	const outcomes: SaveOutcome[] = [];
	const saver = createLayoutSaver(
		() => {
			throw new Error('Not connected');
		},
		(outcome) => outcomes.push(outcome),
	);
	saver.save(layout('one'), 1);
	await tick();
	assert.deepEqual(outcomes, ['failed']);
});

test('rule 0: the layout write is the only thing the saver does; it never adds or removes an app', async () => {
	const { send, calls } = fakeSend();
	const saver = createLayoutSaver(send, () => {});
	assert.deepEqual(Object.keys(saver), ['save']);
	saver.save(layout('one'), 1);
	assert.equal(calls.length, 1);
	assert.deepEqual(Object.keys(calls[0]).sort(), ['name', 'reject', 'resolve', 'rev']);
});
