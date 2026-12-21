// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for the Desktop's glide hook (useFlip.ts), over a stand-in
 * root whose marked elements record the animations asked of them. Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test, { afterEach } from 'node:test';
import React from 'react';
import { shallow } from '../../util/testShallow';
import { FLIP_TIMING, type Box, type FlipState } from './flip';
import { useFlip } from './useFlip';

/** One stand-in element: its box, its key, and the animations asked of it. */
class FakeEl {
	asked: { frames: Keyframe[]; timing: unknown; cancelled: boolean }[] = [];
	constructor(
		public key: string,
		public box: Box
	) {}
	getAttribute(name: string): string | null {
		return name === 'data-flip-key' ? this.key : null;
	}
	getBoundingClientRect(): Box {
		return this.box;
	}
	animate(frames: Keyframe[], timing: unknown): { cancel: () => void } {
		const entry = { frames, timing, cancelled: false };
		this.asked.push(entry);
		return { cancel: () => (entry.cancelled = true) };
	}
}

/** A stand-in root holding the given elements. */
const rootOf = (els: () => FakeEl[]) => ({
	getBoundingClientRect: (): Box => ({ left: 0, top: 0, width: 1280, height: 800 }),
	querySelectorAll: () => els(),
});

/** Sets up a window with or without reduced motion, and Web Animations. */
function setWindow(reduce: boolean, animate = true): void {
	Reflect.set(globalThis, 'window', { matchMedia: () => ({ matches: reduce }) });
	Reflect.set(globalThis, 'Element', { prototype: animate ? { animate: () => undefined } : {} });
}

afterEach(() => {
	Reflect.deleteProperty(globalThis, 'window');
	Reflect.deleteProperty(globalThis, 'Element');
});

/** A component that only calls the hook. */
const Probe = ({ rootRef, state }: { rootRef: React.RefObject<HTMLElement>; state: FlipState }): React.ReactElement => {
	useFlip(rootRef, state);
	return React.createElement('div');
};

const CARDS: FlipState = { composed: false, style: 'cards', planOpen: false };
const ICONS: FlipState = { composed: false, style: 'icons', planOpen: false };

test('a style swap glides the tiles that moved and fades in new ones', () => {
	setWindow(false);
	const a = new FakeEl('tile:a', { left: 0, top: 0, width: 300, height: 100 });
	const b = new FakeEl('tile:b', { left: 324, top: 0, width: 300, height: 100 });
	const c = new FakeEl('tile:c', { left: 0, top: 0, width: 112, height: 120 });
	let els = [a, b];
	const rootRef = { current: rootOf(() => els) } as unknown as React.RefObject<HTMLElement>;
	const view = shallow(Probe, { rootRef, state: CARDS });
	view.render();
	assert.equal(a.asked.length + b.asked.length, 0, 'nothing glides on the first commit');

	// Same state, a commit: nothing glides
	view.render({ state: { ...CARDS } });
	assert.equal(a.asked.length + b.asked.length, 0);

	// Icons: b moves and shrinks, a stays, c is new
	b.box = { left: 120, top: 0, width: 112, height: 120 };
	els = [a, b, c];
	view.render({ state: ICONS });
	assert.equal(a.asked.length, 0, 'a tile that did not move does not glide');
	assert.equal(b.asked.length, 1);
	assert.equal(b.asked[0].timing, FLIP_TIMING);
	assert.match(String(b.asked[0].frames[0].transform), /^translate\(204px, 0px\) scale\(2\.67/);
	assert.equal(b.asked[0].frames[1].transform, 'none');
	assert.deepEqual(c.asked[0].frames, [{ opacity: 0 }, { opacity: 1 }]);

	// The next commit cuts the running glide short before it measures
	view.render({ state: { ...ICONS } });
	assert.equal(b.asked[0].cancelled, true);
});

test('with reduced motion, or without Web Animations, nothing glides', () => {
	for (const [reduce, animate] of [
		[true, true],
		[false, false],
	]) {
		setWindow(reduce, animate);
		const a = new FakeEl('tile:a', { left: 0, top: 0, width: 300, height: 100 });
		const rootRef = { current: rootOf(() => [a]) } as unknown as React.RefObject<HTMLElement>;
		const view = shallow(Probe, { rootRef, state: CARDS });
		view.render();
		a.box = { left: 50, top: 50, width: 112, height: 120 };
		view.render({ state: ICONS });
		assert.equal(a.asked.length, 0);
	}
});

test('a look change that lands over two commits before paint glides from where things were on screen', () => {
	setWindow(false);
	const frames: (() => void)[] = [];
	Reflect.set(globalThis.window, 'requestAnimationFrame', (cb: () => void) => frames.push(cb));
	const a = new FakeEl('tile:a', { left: 0, top: 0, width: 300, height: 100 });
	const rootRef = { current: rootOf(() => [a]) } as unknown as React.RefObject<HTMLElement>;
	const view = shallow(Probe, { rootRef, state: { ...CARDS, planOpen: true } });
	view.render();
	// The plan box minimises; the tile moves only in the next commit, when the reserve lands
	view.render({ state: CARDS });
	a.box = { left: 0, top: 0, width: 420, height: 100 };
	view.render({ state: { ...CARDS } });
	assert.equal(a.asked.length, 1);
	assert.match(String(a.asked[0].frames[0].transform), /scale\(0\.71/);
	// Once painted, a later commit with nothing changed glides nothing
	frames.forEach((cb) => cb());
	view.render({ state: { ...CARDS } });
	assert.equal(a.asked.length, 1);
});
