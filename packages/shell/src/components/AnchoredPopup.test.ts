// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createMenuKeys } from './AnchoredPopup';

test('Up and Down move between the enabled menu items; focus taken from the trigger returns to it once the closing key is over', async () => {
	const doc = ((globalThis as { document?: unknown }).document = { body: {}, activeElement: null as unknown });
	const el = (name: string, disabled = false): HTMLElement => {
		const self = { name, getAttribute: () => (disabled ? 'true' : null), contains: (o: unknown) => o === self, focus: () => (doc.activeElement = self) };
		return self as unknown as HTMLElement;
	};
	const [trigger, a, off, b] = [el('trigger'), el('a'), el('off', true), el('b')];
	const menuKeys = createMenuKeys({ current: { querySelectorAll: () => [a, off, b] } as unknown as HTMLElement }, { current: trigger });
	doc.activeElement = trigger;
	const press = (key: string) => (menuKeys.onKeyDown({ key, target: doc.activeElement, preventDefault() {} } as unknown as KeyboardEvent), (doc.activeElement as { name: string }).name);
	assert.deepEqual(['ArrowDown', 'ArrowDown', 'ArrowUp'].map(press), ['a', 'b', 'a']);
	doc.activeElement = doc.body;
	menuKeys.onClose();
	assert.equal(doc.activeElement, doc.body); // an Enter keypress still to come must not click the trigger
	await new Promise((r) => setTimeout(r));
	assert.equal(doc.activeElement, trigger);
	delete (globalThis as { document?: unknown }).document;
});
