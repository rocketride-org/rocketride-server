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
import { PLAN_TIMING, type Box, type FlipState } from './flip';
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

/** A tile's icon and the tile itself (the glide needs a tile on screen). */
const tileOf = (box: Box): FakeEl[] => [new FakeEl('tile:a', box), new FakeEl('icon:a', box)];

test('with reduced motion, or without Web Animations, nothing glides', () => {
	for (const [reduce, animate] of [
		[true, true],
		[false, false],
	]) {
		setWindow(reduce, animate);
		const [t, a] = tileOf({ left: 0, top: 0, width: 300, height: 100 });
		const rootRef = { current: rootOf(() => [t, a]) } as unknown as React.RefObject<HTMLElement>;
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
	const [t, a] = tileOf({ left: 0, top: 0, width: 300, height: 100 });
	const rootRef = { current: rootOf(() => [t, a]) } as unknown as React.RefObject<HTMLElement>;
	const view = shallow(Probe, { rootRef, state: { ...CARDS, planOpen: true, planPref: false } });
	view.render();
	// The person minimises the plan box; the tile moves only in the next commit, when the reserve lands
	view.render({ state: { ...CARDS, planPref: true } });
	a.box = { left: 0, top: 0, width: 420, height: 100 };
	view.render({ state: { ...CARDS, planPref: true } });
	assert.equal(a.asked.length, 1);
	assert.equal(a.asked[0].timing, PLAN_TIMING);
	assert.match(String(a.asked[0].frames[0].transform), /scale\(0\.71/);
	// Once painted, a later commit with nothing changed glides nothing
	frames.forEach((cb) => cb());
	view.render({ state: { ...CARDS, planPref: true } });
	assert.equal(a.asked.length, 1);
});

test('the plan box opening or minimising because the window crossed its default width is drawn at once', () => {
	setWindow(false);
	const [t, a] = tileOf({ left: 0, top: 0, width: 300, height: 100 });
	const rootRef = { current: rootOf(() => [t, a]) } as unknown as React.RefObject<HTMLElement>;
	const view = shallow(Probe, { rootRef, state: { ...CARDS, planOpen: true } });
	view.render();
	a.box = { left: 0, top: 0, width: 420, height: 100 };
	view.render({ state: CARDS });
	assert.equal(a.asked.length, 0);
});
