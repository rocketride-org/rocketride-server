// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// PREVIEW FOCUS TESTS
// =============================================================================

/// <reference types="node" />

import assert from 'node:assert/strict';
import test from 'node:test';
import { keepKeyboard } from './releaseFocus';

test('an app that takes the keyboard by itself gives it back; one the person is in keeps it', () => {
	const on: Record<string, (e: unknown) => void> = {};
	const listen = { addEventListener: (type: string, fn: (e: unknown) => void) => (on[type] = fn) };
	const chat = { tagName: 'TEXTAREA', focus: () => (doc.activeElement = chat) };
	const search = { tagName: 'INPUT' };
	const frame = { tagName: 'IFRAME', blur: () => undefined, contentDocument: { activeElement: search } };
	const doc: { activeElement: unknown } = { ...listen, activeElement: chat };
	const win = { ...listen, document: doc, setTimeout: (fn: () => void) => fn() };
	const inside: typeof on = {};
	const keeper = keepKeyboard(win as unknown as Window, () => frame as unknown as HTMLIFrameElement);
	keeper.watch({ addEventListener: (type: string, fn: (e: unknown) => void) => (inside[type] = fn) } as unknown as Window);
	const takes = (): boolean => {
		doc.activeElement = frame;
		on.blur({});
		return doc.activeElement === frame;
	};
	assert.equal(takes(), false, 'back to the chat');
	assert.equal(keeper.held(), search, "the app's own focus is remembered");
	on.keydown({ key: 'Tab' });
	assert.equal(takes(), true, 'Tab moves in');
	on.keydown({ key: 'a' });
	assert.equal(takes(), false, 'typing outside ends that');
	inside.pointerdown({});
	assert.equal(takes(), true, 'a press moves in');
	on.pointerdown({});
	assert.equal(takes(), false, 'a press outside ends that');
	inside.pointerover({ target: { tagName: 'DIV' } });
	assert.equal(takes(), false);
	inside.pointerover({ target: frame });
	assert.equal(takes(), true, 'a frame the app embeds');
});
