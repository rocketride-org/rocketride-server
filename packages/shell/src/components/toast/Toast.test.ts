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
import { TOAST_MS, TOAST_OPEN_MS, showToast, toastStore } from './Toast';

beforeEach(() => {
	mock.timers.enable({ apis: ['setTimeout'] });
});

afterEach(() => {
	toastStore.clear();
	mock.timers.reset();
});

test('a new toast replaces the one showing', () => {
	showToast('First.');
	const first = toastStore.get();
	showToast('Second.');
	const second = toastStore.get();
	assert.equal(second?.text, 'Second.');
	assert.notEqual(second?.id, first?.id);
});

test('a plain toast clears after 3200 ms', () => {
	showToast('Saved.');
	mock.timers.tick(TOAST_MS - 1);
	assert.equal(toastStore.get()?.text, 'Saved.');
	mock.timers.tick(1);
	assert.equal(toastStore.get(), null);
});

test('a toast with an Open link clears after 5000 ms', () => {
	showToast('Added.', { label: 'Open', onOpen: () => {} });
	mock.timers.tick(TOAST_MS);
	assert.equal(toastStore.get()?.text, 'Added.');
	mock.timers.tick(TOAST_OPEN_MS - TOAST_MS);
	assert.equal(toastStore.get(), null);
});

test('a replaced toast gets its own full time', () => {
	showToast('First.');
	mock.timers.tick(TOAST_MS - 100);
	showToast('Second.');
	mock.timers.tick(200);
	assert.equal(toastStore.get()?.text, 'Second.');
	mock.timers.tick(TOAST_MS);
	assert.equal(toastStore.get(), null);
});

test('clear() empties it and tells subscribers', () => {
	let calls = 0;
	const off = toastStore.subscribe(() => calls++);
	showToast('Saved.');
	toastStore.clear();
	off();
	assert.equal(toastStore.get(), null);
	assert.equal(calls, 2);
});
