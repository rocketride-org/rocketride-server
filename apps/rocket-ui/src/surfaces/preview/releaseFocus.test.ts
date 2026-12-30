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
import { pauseWhenAway } from './framePause';
import { keepPictures } from './appPicture';
import type { WebDevSession } from './session/devSession';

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

test('an app that animates draws no frames while the person is elsewhere, and goes on from a press inside it', () => {
	const on: Record<string, (e: unknown) => void> = {};
	const inside: typeof on = {};
	const doc = { activeElement: null, addEventListener: (type: string, fn: (e: unknown) => void) => (on[type] = fn) };
	const asked: FrameRequestCallback[] = [];
	let time = 0;
	const app = {
		performance: { now: () => time },
		requestAnimationFrame: (callback: FrameRequestCallback) => asked.push(callback),
		cancelAnimationFrame: () => undefined,
		addEventListener: (type: string, fn: (e: unknown) => void) => (inside[type] = fn),
	};
	let drawn = 0;
	const draw = (): void => void (drawn++, app.requestAnimationFrame(draw));
	const frames = (count: number): void => {
		for (let i = 0; i < count; i++) for (const callback of asked.splice(0)) callback((time += 16));
	};
	const told: boolean[] = [];
	const pause = pauseWhenAway({ document: doc } as unknown as Window, (paused) => told.push(paused));
	pause.watch(app as unknown as Window);
	pause.allow(true);
	app.requestAnimationFrame(draw);
	frames(200);
	assert.equal(drawn, 60, 'its first frames are drawn, then none');
	assert.deepEqual(told, [true]);
	inside.pointerdown({});
	frames(200);
	assert.equal(drawn, 260, 'the person is in it');
	on.pointerdown({});
	frames(10);
	assert.equal(drawn, 261, 'back in the chat');
	pause.allow(false);
	frames(100);
	assert.equal(drawn, 361, 'a build or a check needs it running');
	assert.deepEqual(told, [true, false, true, false]);
	asked.length = 0;
	time += 1000;
	pause.allow(true);
	app.requestAnimationFrame(() => void drawn++);
	frames(1);
	assert.equal(drawn, 362, 'one frame long after the animation ended is drawn');
});

test("leaving an app takes its picture, but not while changes wait for an approval nor of the shell's error page", () => {
	const app = {} as Window;
	const say = { watch: (_: { state: string }): void => undefined, console: (_: { text: string }): void => undefined };
	const off = (): void => undefined;
	const session = {
		folder: 'daybook-ui',
		workspaceScope: { kind: 'user' },
		picturable: app as Window | null,
		subscribeWatch: (fn: typeof say.watch) => ((say.watch = fn), off),
		subscribePreview: () => off,
		subscribeConsole: (fn: typeof say.console) => ((say.console = fn), off),
	};
	let taken = 0;
	const keeper = keepPictures(session as unknown as WebDevSession, async () => (taken++, null));
	const leaves = (): number => {
		taken = 0;
		keeper.leave();
		return taken;
	};
	assert.equal(leaves(), 1);
	session.picturable = null;
	assert.equal(leaves(), 0, 'held for an approval, or failed');
	session.picturable = app;
	say.console({ text: '[Daybook] App crashed: TypeError' });
	assert.equal(leaves(), 0, 'the error page');
	say.watch({ state: 'building' });
	assert.equal(leaves(), 1, 'a new build shows the app again');
	keeper.stop();
});
