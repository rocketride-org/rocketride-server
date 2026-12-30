// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * A view's monitor subscriptions, each held by itself (heldMonitors.ts): a
 * refused one is asked for again at the next connection, alone, and every
 * one held is released whatever became of the others.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { heldMonitors } from './heldMonitors';

const WANTED = [
	{ key: 'dev', types: ['summary', 'task'] },
	{ key: 'published', types: ['summary'] },
	{ key: 'global', types: ['task'] },
];

/** A client that records what it is asked, and refuses the keys named. */
function client(refuses: Set<string>) {
	const added: string[] = [];
	const removed: string[] = [];
	return {
		added,
		removed,
		addMonitor: async (key: string): Promise<void> => {
			added.push(key);
			if (refuses.has(key)) throw new Error(`refused ${key}`);
		},
		removeMonitor: async (key: string): Promise<void> => {
			removed.push(key);
		},
	};
}

/** Lets the requests asked so far answer. */
const answered = (): Promise<void> => new Promise((resolve) => setImmediate(resolve));

test('a refused subscription is asked for again at the next connection, and the held ones are not', async () => {
	const refuses = new Set(['published']);
	const server = client(refuses);
	const monitors = heldMonitors(WANTED);

	monitors.add(server);
	await answered();
	assert.deepEqual(server.added, ['dev', 'published', 'global']);

	// The next connection: only the one that failed
	refuses.clear();
	monitors.add(server);
	await answered();
	assert.deepEqual(server.added, ['dev', 'published', 'global', 'published']);

	// And nothing once all are held
	monitors.add(server);
	assert.equal(server.added.length, 4);
});

test('a held subscription is released also when another was refused', async () => {
	const server = client(new Set(['dev']));
	const monitors = heldMonitors(WANTED);

	monitors.add(server);
	await answered();
	monitors.release(server);
	await answered();

	assert.deepEqual(server.removed, ['published', 'global']);
	// Released once: a second release asks nothing
	monitors.release(server);
	await answered();
	assert.equal(server.removed.length, 2);
});

test('a view that goes while its add is on its way removes it once taken, and removes nothing when it was refused', async () => {
	// Each add answers when the test says so
	const answers = new Map<string, (taken: boolean) => void>();
	const removed: string[] = [];
	const server = {
		addMonitor: (key: string): Promise<void> => new Promise((resolve, reject) => answers.set(key, (taken) => (taken ? resolve() : reject(new Error('refused'))))),
		removeMonitor: async (key: string): Promise<void> => void removed.push(key),
	};
	const monitors = heldMonitors(WANTED);

	monitors.add(server);
	monitors.release(server);
	await answered();
	// Nothing is removed before the adds answer: a remove queued behind an add that is then refused
	// would take the reference of another view that holds the same key
	assert.deepEqual(removed, []);

	answers.get('dev')?.(true);
	answers.get('published')?.(false);
	answers.get('global')?.(true);
	await answered();
	assert.deepEqual(removed, ['dev', 'global']);
});

test('every subscription held is released, with its own types', async () => {
	const removed: Array<[string, string[]]> = [];
	const server = { addMonitor: async (): Promise<void> => undefined, removeMonitor: async (key: string, types: string[]): Promise<void> => void removed.push([key, types]) };
	const monitors = heldMonitors(WANTED);

	monitors.add(server);
	await answered();
	monitors.release(server);
	await answered();

	assert.deepEqual(removed, [
		['dev', ['summary', 'task']],
		['published', ['summary']],
		['global', ['task']],
	]);
});
