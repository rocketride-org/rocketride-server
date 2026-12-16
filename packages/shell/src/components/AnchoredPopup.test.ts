// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createMenuKeys } from './AnchoredPopup';

test('Up and Down move between the enabled menu items; focus taken from the trigger returns to it on close', () => {
	const doc: { body: object; activeElement: unknown } = { body: {}, activeElement: null };
	(globalThis as { document?: unknown }).document = doc;
	const el = (name: string, disabled = false): HTMLElement => {
		const self = { name, getAttribute: () => (disabled ? 'true' : null), contains: (o: unknown) => o === self, focus: () => (doc.activeElement = self) };
		return self as unknown as HTMLElement;
	};
	const [trigger, a, off, b] = [el('trigger'), el('a'), el('off', true), el('b')];
	const menuKeys = createMenuKeys({ current: { querySelectorAll: () => [a, off, b] } as unknown as HTMLElement }, { current: trigger });
	doc.activeElement = trigger;
	const seen = ['ArrowDown', 'ArrowDown', 'ArrowUp'].map((key) => {
		menuKeys.onKeyDown({ key, target: doc.activeElement, preventDefault() {} } as unknown as KeyboardEvent);
		return (doc.activeElement as { name: string }).name;
	});
	assert.deepEqual(seen, ['a', 'b', 'a']);
	doc.activeElement = doc.body;
	menuKeys.onClose();
	assert.equal(doc.activeElement, trigger);
	delete (globalThis as { document?: unknown }).document;
});
