// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import assert from 'node:assert/strict';
import Module, { createRequire } from 'node:module';
import { test } from 'node:test';
import type { ReactElement } from 'react';
import type { RocketMode } from './rocketMode';

// Stub useRocketMode (it reads the shell's prefs) with a plain function, so ModeSlider can be called directly.
const load = createRequire(__filename);
let mode: RocketMode = 'coder';
const calls: RocketMode[] = [];
const stub = new Module(load.resolve('./rocketMode'));
stub.loaded = true;
stub.exports = { useRocketMode: () => ({ mode, ready: true, setMode: (m: RocketMode) => calls.push(m) }) };
(load.cache as Record<string, unknown>)[stub.id] = stub;
const { ModeSlider } = load('./ModeSlider') as typeof import('./ModeSlider');

type El = ReactElement<Record<string, any>>;
const tree = (m: RocketMode): El => ((mode = m), (calls.length = 0), (ModeSlider as (p: object) => El)({}));

test('a radiogroup whose aria-checked and roving tab stop follow the mode', () => {
	for (const m of ['coder', 'builder'] as const) {
		const radios = (tree(m).props.children as El[]).map((r) => [r.props['data-mode'], r.props.role, r.props['aria-checked'], r.props.tabIndex]);
		assert.deepEqual(radios, [
			['coder', 'radio', m === 'coder', m === 'coder' ? 0 : -1],
			['builder', 'radio', m === 'builder', m === 'builder' ? 0 : -1],
		]);
	}
});

test('click picks a mode; arrows flip it and move focus; a held arrow flips it once; other keys and modified arrows pass through', () => {
	const t = tree('coder');
	(t.props.children as El[])[1].props.onClick();
	let prevented = 0;
	let focused = '';
	const key = (k: string, mods = {}) => t.props.onKeyDown({ key: k, ...mods, preventDefault: () => prevented++, currentTarget: { querySelector: (s: string) => ({ focus: () => (focused = s) }) } });
	for (const k of ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown']) key(k);
	for (const mods of [{ altKey: true }, { ctrlKey: true }, { metaKey: true }]) key('ArrowLeft', mods);
	key('ArrowRight', { repeat: true });
	key('Enter');
	assert.deepEqual(calls, ['builder', 'builder', 'builder', 'builder', 'builder']);
	assert.equal(prevented, 5);
	assert.equal(focused, '[data-mode="builder"]');
});
