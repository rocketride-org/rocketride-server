// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

/**
 * The hook itself, mounted: the level of a run whose raising request the panes
 * trimmed from their events, and the same after a seek starts them again.
 */

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test, type TestContext } from 'node:test';
import React from 'react';

import type { TaskEventMessage, TaskEventSession, TaskShowItem, TaskTimeline, UseTaskEventsResult } from './useTaskEvents';

const load = createRequire(__filename);

/** One event of the stream. */
function event(name: string, body: Record<string, unknown>): TaskEventMessage {
	return { event: name, body: { eventTime: 0, logSeq: 0, ...body } };
}

/** The run's begin marker, at 1000 and logSeq 1, started without tracing. */
const BEGIN = event('apaevt_log_lifecycle', { action: 'run-begin', eventTime: 1000, logSeq: 1, traceLevel: 'none' });

/** The run as the chapters say it: under way, and not traced. */
const TIMELINE: TaskTimeline = {
	chapters: [{ beginTime: 1000, beginSeq: 1, endTime: null, outcome: null, traceLevel: 'none' }],
	segments: [],
	horizonSeq: 0,
	completed: false,
};

/** The hook's transport tick (PLAYBACK_TICK_MS in useTaskEvents.ts): each one moves the position. */
const TICK_MS = 120;

/**
 * A session that shows the events it holds now, all at once.
 *
 * @param held - Returns the events the session holds at the time of a show.
 * @param shown - Called once a show has handed over all it holds.
 * @returns The session.
 */
function sessionOf(held: () => TaskEventMessage[], shown: () => void): TaskEventSession {
	return {
		show: async (position: number | 'live', _speed: number, cb: (item: TaskShowItem) => void) => {
			cb({ snapshot: { position: typeof position === 'number' ? position : 0, status: null } });
			for (const message of held()) cb({ event: message });
			shown();
		},
		seek: async () => {},
		getStatus: async () => null,
		play: async () => {},
		getTrace: async () => ({ events: [] }),
		pause: () => {},
		ingestLive: () => {},
		closeEventStream: () => {},
	};
}

/**
 * Installs the smallest document react-dom/client works against for a tree that draws nothing.
 *
 * @returns The element to render into, and a function that removes the globals again.
 */
function installDom(): { container: unknown; uninstall: () => void } {
	const listeners = { addEventListener() {}, removeEventListener() {} };
	const document = { nodeType: 9, activeElement: null, ...listeners };
	const globals = globalThis as unknown as Record<string, unknown>;
	// React reads window.event for an update's priority and window.HTMLIFrameElement while it saves focus
	globals.window = { document, event: undefined, HTMLIFrameElement: class {} };
	globals.document = document;
	globals.IS_REACT_ACT_ENVIRONMENT = true;
	return {
		container: { nodeType: 1, nodeName: 'DIV', tagName: 'DIV', namespaceURI: 'http://www.w3.org/1999/xhtml', ownerDocument: document, textContent: '', ...listeners },
		uninstall: () => {
			delete globals.window;
			delete globals.document;
			delete globals.IS_REACT_ACT_ENVIRONMENT;
		},
	};
}

test("a request trimmed from the panes' events still raises its run, until a seek starts the events again", async (t: TestContext) => {
	// The ticker that moves the position runs on the test's clock
	t.mock.timers.enable({ apis: ['setInterval'] });
	const dom = installDom();
	// step: loaded only now, so react-dom sees the stand-in document from its first line
	const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
	const { useTaskEvents } = load('./useTaskEvents') as typeof import('./useTaskEvents');
	const root = createRoot(dom.container as HTMLElement);
	try {
		// step: the run's one traced request, then more events than the panes hold (50,000): the oldest 10,000 are trimmed
		const request = event('apaevt_flow', { eventTime: 1000.5, logSeq: 2, traceId: '1.0.1', traceLevel: 'full' });
		const filler = Array.from({ length: 50_000 }, (_, i) => event('output', { eventTime: 1001 + i / 100, logSeq: 3 + i }));
		let held = [BEGIN, request, ...filler];
		let shown = () => {};
		/** Resolves when the session's next show has handed over all it holds. */
		const nextShow = () => new Promise<void>((resolve) => (shown = resolve));
		const session = sessionOf(
			() => held,
			() => shown()
		);

		let hook: UseTaskEventsResult | null = null;
		/** Draws nothing; keeps what the hook returned. */
		function Probe(): null {
			hook = useTaskEvents({ session, timeline: TIMELINE });
			return null;
		}

		// step: mounted live, the hook shows the open run from its begin; one tick of the ticker puts the position at now
		let showing = nextShow();
		await React.act(async () => root.render(React.createElement(Probe)));
		await React.act(() => showing);
		// fake-clock: the ticker alone moves the position, so the test moves it by one tick
		await React.act(async () => t.mock.timers.tick(TICK_MS));
		const live = hook as unknown as UseTaskEventsResult;
		assert.equal(live.player.mode, 'live');
		assert.deepEqual(live.rangeEvents(0, 1000.99), [], 'the begin and the request were trimmed');
		assert.equal(live.rangeEvents(0, Number.POSITIVE_INFINITY).length, 40_002);
		assert.equal(live.trackEvents().chapter?.traceLevel, 'full', 'the trimmed request still raises the run');

		// step: a seek behind what the panes hold starts their events again from the session, which now holds a
		// history in which the run's request was not traced: what was trimmed before counts no more
		held = [BEGIN, event('apaevt_flow', { eventTime: 1000.5, logSeq: 2, traceId: '1.0.1', traceLevel: 'none' })];
		showing = nextShow();
		await React.act(async () => {
			live.controller.seekToTime(1000.6);
		});
		await React.act(() => showing);
		const sought = hook as unknown as UseTaskEventsResult;
		assert.equal(sought.player.cursorTime, 1000.6);
		assert.equal(sought.rangeEvents(0, Number.POSITIVE_INFINITY).length, 2, 'the seek started the events again');
		assert.equal(sought.trackEvents().chapter?.traceLevel, 'none');
	} finally {
		await React.act(async () => root.unmount());
		dom.uninstall();
	}
});
