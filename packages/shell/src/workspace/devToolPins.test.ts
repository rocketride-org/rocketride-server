// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

// =============================================================================
// DEV TOOL PINS — a workspace with no list reads the default with the Playground
// =============================================================================
//
// Until the first install, removal or move, a workspace's toolbar is today's
// default (the host's builtins) with the Playground after them, where a first
// install would put it. The first write stores the list, and from then on the
// stored list is read as it is, even when it is empty.
// =============================================================================

// The shell tsconfig deliberately keeps the browser surface node-free
// ("types": []); this co-located node:test suite opts back in explicitly.
/// <reference types="node" />

import assert from 'node:assert/strict';
import test from 'node:test';
import { applyContainerOrder, containerIdOf, DEFAULT_STORE_TOOL_PINS, DEV_TOOL_PINS_KEY, hasDevToolPins, isStoreToolPin, keepDefaultStoreTools, orderByPins, readDevToolPinsOrDefault, storeToolIds } from './devToolPins';

/** A host's builtins as Rocket Builder materialises them on a first install. */
const BUILTINS = ['builtin.apps', 'builtin.nodes', 'builtin.pipelines'];

/** The Playground's app id, as the manifest lists it. */
const PLAYGROUND = 'rocketride.playground';

test('the default store tools are the Playground, by its app id, and never a builtin', () => {
	assert.deepEqual(DEFAULT_STORE_TOOL_PINS, [PLAYGROUND]);
	assert.ok(DEFAULT_STORE_TOOL_PINS.every(isStoreToolPin));
});

test('only a stored list counts: absent and unreadable are no list, an empty list is one', () => {
	assert.equal(hasDevToolPins(undefined), false);
	assert.equal(hasDevToolPins({}), false);
	assert.equal(hasDevToolPins({ [DEV_TOOL_PINS_KEY]: undefined }), false);
	assert.equal(hasDevToolPins({ [DEV_TOOL_PINS_KEY]: 'rocketride.sql' }), false);
	assert.equal(hasDevToolPins({ [DEV_TOOL_PINS_KEY]: [] }), true);
	assert.equal(hasDevToolPins({ [DEV_TOOL_PINS_KEY]: ['rocketride.sql'] }), true);
});

test('a workspace with no list reads as the builtins with the Playground after them', () => {
	assert.deepEqual(readDevToolPinsOrDefault({}, BUILTINS), [...BUILTINS, PLAYGROUND]);
	assert.deepEqual(readDevToolPinsOrDefault(undefined, BUILTINS), [...BUILTINS, PLAYGROUND]);
	// A host that cannot know its builtins (the VS Code extension host) reads the Playground alone
	assert.deepEqual(readDevToolPinsOrDefault({}, []), [PLAYGROUND]);
	// The store tools a host loads for it: the Playground
	assert.deepEqual(storeToolIds(readDevToolPinsOrDefault({}, BUILTINS)), [PLAYGROUND]);
	// The rail's containers, in the order the toolbar shows them
	assert.deepEqual(readDevToolPinsOrDefault({}, BUILTINS).map(containerIdOf), ['apps', 'nodes', 'pipelines', `tool:${PLAYGROUND}`]);
});

test('a stored list is read as it is: the default never comes back', () => {
	const arranged = ['builtin.pipelines', 'rocketride.sql', 'builtin.apps'];
	assert.deepEqual(readDevToolPinsOrDefault({ [DEV_TOOL_PINS_KEY]: arranged }, BUILTINS), arranged);
	assert.deepEqual(readDevToolPinsOrDefault({ [DEV_TOOL_PINS_KEY]: [] }, BUILTINS), []);
	assert.deepEqual(readDevToolPinsOrDefault({ [DEV_TOOL_PINS_KEY]: [PLAYGROUND, 'rocketride.sql'] }, BUILTINS), [PLAYGROUND, 'rocketride.sql']);
});

test('the default is a fresh list each read: writing to it changes nothing shared', () => {
	const first = readDevToolPinsOrDefault({}, BUILTINS);
	first.push('rocketride.sql');
	assert.deepEqual(readDevToolPinsOrDefault({}, BUILTINS), [...BUILTINS, PLAYGROUND]);
	assert.deepEqual(DEFAULT_STORE_TOOL_PINS, [PLAYGROUND]);
	assert.deepEqual(BUILTINS, ['builtin.apps', 'builtin.nodes', 'builtin.pipelines']);
});

test('removing the Playground from the default stores a list it stays out of', () => {
	const removed = readDevToolPinsOrDefault({}, BUILTINS).filter((id) => id !== PLAYGROUND);
	assert.deepEqual(readDevToolPinsOrDefault({ [DEV_TOOL_PINS_KEY]: removed }, BUILTINS), BUILTINS);
	// Even when nothing is left: a stored [] is the person's own, and the default never comes back
	const emptied = readDevToolPinsOrDefault({}, []).filter((id) => id !== PLAYGROUND);
	assert.deepEqual(emptied, []);
	assert.deepEqual(readDevToolPinsOrDefault({ [DEV_TOOL_PINS_KEY]: emptied }, BUILTINS), []);
});

test('an install or a move from the default stores the Playground where it showed', () => {
	// An install appends to the list the rail shows
	const installed = [...readDevToolPinsOrDefault({}, BUILTINS), 'rocketride.sql'];
	assert.deepEqual(readDevToolPinsOrDefault({ [DEV_TOOL_PINS_KEY]: installed }, BUILTINS), [...BUILTINS, PLAYGROUND, 'rocketride.sql']);
	// A move folds the new order into it; the Playground keeps its place among the rest
	const moved = applyContainerOrder(['pipelines', 'apps', 'nodes', `tool:${PLAYGROUND}`], readDevToolPinsOrDefault({}, BUILTINS));
	assert.deepEqual(moved, ['builtin.pipelines', 'builtin.apps', 'builtin.nodes', PLAYGROUND]);
	// A move in a chrome that does not show the Playground (the server does not list it) keeps it waiting in the list
	const unlisted = applyContainerOrder(['nodes', 'apps', 'pipelines'], readDevToolPinsOrDefault({}, BUILTINS));
	assert.deepEqual(unlisted, ['builtin.nodes', 'builtin.apps', 'builtin.pipelines', PLAYGROUND]);
});

/** Rocket Builder's rail as it declares it: Explorer first, the tools before Dev Tools. */
const RAIL = ['explorer', 'scm', 'apps', 'nodes', 'pipelines', `tool:${PLAYGROUND}`, 'tool:rocketride.sql', 'toolStore'].map((id) => ({ id }));
const order = (pins: string[]): string[] => orderByPins(RAIL, pins).map((c) => c.id);

test('orderByPins: no list draws the rail as declared', () => {
	assert.deepEqual(
		order([]),
		RAIL.map((c) => c.id)
	);
});

test('orderByPins: a list that names only some containers leaves the rest where they were (Explorer stays first after an install)', () => {
	// What a first install writes: the builtin tools, then the tools
	assert.deepEqual(
		order([...BUILTINS, PLAYGROUND, 'rocketride.sql']),
		RAIL.map((c) => c.id)
	);
	// Two named containers swap their slots; nothing else moves
	assert.deepEqual(order(['builtin.pipelines', 'builtin.apps']), ['explorer', 'scm', 'pipelines', 'nodes', 'apps', `tool:${PLAYGROUND}`, 'tool:rocketride.sql', 'toolStore']);
});

test('orderByPins: a list that names every container (a drag writes them all) is the order exactly', () => {
	const dragged = ['builtin.pipelines', 'builtin.explorer', 'builtin.scm', 'builtin.apps', 'builtin.nodes', 'rocketride.sql', PLAYGROUND, 'builtin.toolStore'];
	assert.deepEqual(order(dragged), ['pipelines', 'explorer', 'scm', 'apps', 'nodes', 'tool:rocketride.sql', `tool:${PLAYGROUND}`, 'toolStore']);
});

test('orderByPins: a container the list never named keeps its declared slot', () => {
	// The list predates Source Control: it stays second, not last
	const before = ['builtin.explorer', 'builtin.apps', 'builtin.nodes', 'builtin.pipelines', PLAYGROUND, 'rocketride.sql', 'builtin.toolStore'];
	assert.deepEqual(
		order(before),
		RAIL.map((c) => c.id)
	);
});

test('keepDefaultStoreTools: a first write keeps the Playground it could not draw, before Dev Tools', () => {
	const folded = applyContainerOrder(['nodes', 'explorer', 'scm', 'apps', 'pipelines', 'toolStore'], []);
	assert.deepEqual(keepDefaultStoreTools(folded), ['builtin.nodes', 'builtin.explorer', 'builtin.scm', 'builtin.apps', 'builtin.pipelines', PLAYGROUND, 'builtin.toolStore']);
	// With no Dev Tools container, last
	assert.deepEqual(keepDefaultStoreTools(['builtin.apps']), ['builtin.apps', PLAYGROUND]);
	// Already there (the chrome drew it): unchanged, and a copy
	const drawn = ['builtin.apps', PLAYGROUND, 'builtin.toolStore'];
	const kept = keepDefaultStoreTools(drawn);
	assert.deepEqual(kept, drawn);
	assert.notEqual(kept, drawn);
});
