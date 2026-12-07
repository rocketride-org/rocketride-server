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

// =============================================================================
// PIN EDITS — the strip's writes wait for the bag's first snapshot
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { applyPinsEdit, pinEdit, restorePinOnce, unpinEdit } from './pinEdits';
import type { PinsBag } from './pinEdits';

/** This host's builtins, as pin ids. */
const BUILTINS = ['builtin.explorer', 'builtin.pipelines'];

/** A bag whose snapshot lands when `land` is called, with the lists it stored. */
interface FakeBag {
	bag: PinsBag;
	writes: string[][];
	land: (stored: string[]) => Promise<void>;
}

/**
 * A mirrored bag: empty until its snapshot lands, as the realm's store is.
 *
 * @param loaded - Whether its snapshot has already landed.
 * @param stored - The list it holds once landed.
 * @returns The bag, its writes, and the landing.
 */
function fakeBag(loaded: boolean, stored: string[] = []): FakeBag {
	// step: the list the bag holds: nothing until it lands, unless it already has
	let list: string[] = loaded ? stored : [];
	let resolve: () => void = () => undefined;
	const ready = loaded ? Promise.resolve() : new Promise<void>((r) => (resolve = r));
	const writes: string[][] = [];
	// step: reads see the list as it stands; each write is kept and becomes the list
	const bag: PinsBag = {
		loaded,
		ready,
		read: () => list,
		write: (next) => {
			writes.push(next);
			list = next;
		},
	};
	// step: landing fills the list, settles `ready`, and lets the waiting edits run
	const land = async (landed: string[]): Promise<void> => {
		list = landed;
		resolve();
		await ready;
		await Promise.resolve();
	};
	return { bag, writes, land };
}

test('pinEdit: appends; already pinned stores nothing; an empty list materialises the builtins first', () => {
	assert.deepEqual(pinEdit('acme.tool', BUILTINS)(['builtin.explorer']), ['builtin.explorer', 'acme.tool']);
	assert.equal(pinEdit('acme.tool', BUILTINS)(['acme.tool']), null);
	assert.deepEqual(pinEdit('acme.tool', BUILTINS)([]), [...BUILTINS, 'acme.tool']);
});

test('unpinEdit: takes the tool out and keeps the rest in order', () => {
	assert.deepEqual(unpinEdit('acme.tool')(['builtin.explorer', 'acme.tool', 'rocketride.playground']), ['builtin.explorer', 'rocketride.playground']);
});

test('applyPinsEdit: a loaded bag stores the edit at once, from the list as stored', () => {
	const { bag, writes } = fakeBag(true, ['builtin.explorer', 'rocketride.playground']);
	applyPinsEdit(bag, pinEdit('acme.tool', BUILTINS));
	assert.deepEqual(writes, [['builtin.explorer', 'rocketride.playground', 'acme.tool']]);
});

test('applyPinsEdit: an edit made before the snapshot lands waits for it and applies to the stored list', async () => {
	const { bag, writes, land } = fakeBag(false);
	// An Install clicked while the bag is still empty: nothing is stored yet.
	applyPinsEdit(bag, pinEdit('acme.tool', BUILTINS));
	applyPinsEdit(bag, unpinEdit('globex.old'));
	assert.deepEqual(writes, []);
	// The workspace's own list lands: both edits apply to it, in order, and keep its Playground.
	await land(['builtin.explorer', 'rocketride.playground', 'globex.old']);
	assert.deepEqual(writes, [
		['builtin.explorer', 'rocketride.playground', 'globex.old', 'acme.tool'],
		['builtin.explorer', 'rocketride.playground', 'acme.tool'],
	]);
});

test('restorePinOnce: puts a missing builtin back once, before the first builtin, and never again', () => {
	const MARK = 'agentPinRestored';
	// A strip stored while the Agent was off: it goes back in, ahead of the other builtins, in one write with the marker.
	assert.deepEqual(restorePinOnce({ devToolPins: ['acme.tool', 'builtin.explorer', 'builtin.pipelines'] }, 'builtin.agent', MARK), {
		devToolPins: ['acme.tool', 'builtin.agent', 'builtin.explorer', 'builtin.pipelines'],
		[MARK]: true,
	});
	// Nothing missing, or no stored list (the default holds every builtin): only the marker, so a later removal sticks.
	assert.deepEqual(restorePinOnce({ devToolPins: ['builtin.agent', 'builtin.explorer'] }, 'builtin.agent', MARK), { [MARK]: true });
	assert.deepEqual(restorePinOnce({}, 'builtin.agent', MARK), { [MARK]: true });
	// The user removed the Agent after the run: it stays out.
	assert.equal(restorePinOnce({ devToolPins: ['builtin.explorer'], [MARK]: true }, 'builtin.agent', MARK), null);
});
