// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for the toast store (Toast.tsx): one toast at a time, a
 * new one replaces the old, it clears itself after its time, and `clear()`
 * empties it. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test, { afterEach, beforeEach, mock } from 'node:test';
import { TOAST_ACTION_MS, TOAST_MS, showToast, toastStore } from './Toast';

beforeEach(() => {
	mock.timers.enable({ apis: ['setTimeout'] });
});

afterEach(() => {
	toastStore.clear();
	mock.timers.reset();
});

test('a toast fades out after its time, one with a button after five seconds', () => {
	showToast('Saved.');
	mock.timers.tick(TOAST_MS - 1);
	assert.equal(toastStore.get()?.leaving, undefined);
	mock.timers.tick(1);
	assert.equal(toastStore.get()?.leaving, true);
	mock.timers.tick(200);
	assert.equal(toastStore.get(), null);

	showToast('Added.', { label: 'Open', onAction: () => undefined });
	mock.timers.tick(TOAST_ACTION_MS - 1);
	assert.equal(toastStore.get()?.leaving, undefined);
	mock.timers.tick(1);
	assert.equal(toastStore.get()?.leaving, true);
});

test('a new toast replaces the one showing and gets its own full time', () => {
	showToast('First.');
	mock.timers.tick(TOAST_MS - 100);
	showToast('Second.');
	mock.timers.tick(200);
	assert.equal(toastStore.get()?.text, 'Second.');
	mock.timers.tick(TOAST_MS - 200);
	assert.equal(toastStore.get()?.leaving, true);
	mock.timers.tick(200);
	assert.equal(toastStore.get(), null);
});
