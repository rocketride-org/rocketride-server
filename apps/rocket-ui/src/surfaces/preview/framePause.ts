// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// PREVIEW PAUSE — an app beside a chat draws its animation frames only while the person is in it
// =============================================================================
//
// The preview is a same-origin frame on the Builder's own thread, so a game's every frame is taken from the
// chat's typing and scrolling. While the person is elsewhere the app's requestAnimationFrame callbacks are kept
// back and its last drawing stays on screen. Only those callbacks: its timers, sounds, requests, CSS animations
// and videos go on, and it keeps its state. A callback kept back runs with the time of the frame it does run
// in, as after a browser tab comes back from the background.

/** How many frames in a row an app must have drawn before it is paused: its first drawing is never kept back. */
const FIRST_FRAMES = 60;

/** Frames further apart than this are not one animation: an app that asks for a frame now and then is never paused. */
const SAME_RUN_MS = 250;

/** What {@link pauseWhenAway} answers. */
export interface PreviewPause {
	/** Takes over the frames of the document the preview loaded (same-origin); the one before it is let go. */
	watch(app: Window | null): void;
	/** Whether the app may be paused at all: false while a build or a check needs it running, which also wakes it. */
	allow(may: boolean): void;
	stop(): void;
}

/**
 * Pauses the animation frames of an app in a preview while the person is not in it. They are in it from a
 * press, a key or a scroll inside the app until one outside it. An app is paused only once it has drawn
 * {@link FIRST_FRAMES} frames in a row, so one that does not animate is left alone.
 *
 * @param win - The window the preview lives in.
 * @param onPaused - Told when frames start being kept back, and when they run again.
 */
export function pauseWhenAway(win: Window, onPaused: (paused: boolean) => void): PreviewPause {
	const off = new AbortController();
	let inApp = false;
	let allowed = false;
	// the app's own frame request, as its window had it before it was taken over
	let request: ((callback: FrameRequestCallback) => number) | null = null;
	let restore = (): void => undefined;
	// frames drawn in a row since the app last woke, and when the last one was
	let run = 0;
	let lastFrame = 0;
	let told = false;
	// callbacks kept back, by the id the app was given; and the browser's id of each one let go since
	const kept = new Map<number, FrameRequestCallback>();
	const letGo = new Map<number, number>();
	let nextId = 0;
	const away = (): boolean => allowed && !inApp;

	const wake = (): void => {
		run = 0;
		for (const [id, callback] of [...kept]) {
			kept.delete(id);
			try {
				const native = request?.((time) => {
					letGo.delete(id);
					callback(time);
				});
				if (native !== undefined) letGo.set(id, native);
			} catch {
				/* the document is gone, and its frames with it */
			}
		}
		if (told) onPaused((told = false));
	};
	const here = (): void => {
		inApp = true;
		wake();
	};
	const gone = (): void => void (inApp = false);

	const { signal } = off;
	for (const type of ['pointerdown', 'keydown', 'wheel'] as const) win.document.addEventListener(type, gone, { capture: true, passive: true, signal });
	win.document.addEventListener('focusin', () => win.document.activeElement?.tagName !== 'IFRAME' && gone(), { signal });

	return {
		watch: (next) => {
			restore();
			kept.clear();
			letGo.clear();
			request = null;
			inApp = false;
			run = 0;
			if (told) onPaused((told = false));
			if (!next) return;
			try {
				const own = next.requestAnimationFrame;
				const cancel = next.cancelAnimationFrame;
				const native = (callback: FrameRequestCallback): number => own.call(next, callback);
				const paced = (callback: FrameRequestCallback): number => {
					// an animation that ended long ago: this request starts a new run. Not while one is kept back, or a timer would wake it
					if (!kept.size && next.performance.now() - lastFrame > SAME_RUN_MS) run = 0;
					if (away() && run >= FIRST_FRAMES) {
						kept.set(--nextId, callback);
						if (!told) onPaused((told = true));
						return nextId;
					}
					return native((time) => {
						// callbacks of one frame share its time, and count once
						if (time !== lastFrame) run = time - lastFrame > SAME_RUN_MS ? 1 : run + 1;
						lastFrame = time;
						callback(time);
					});
				};
				const unpaced = (id: number): void => {
					if (kept.delete(id)) return;
					cancel.call(next, letGo.get(id) ?? id);
					letGo.delete(id);
				};
				next.requestAnimationFrame = paced;
				next.cancelAnimationFrame = unpaced;
				for (const type of ['pointerdown', 'keydown', 'wheel'] as const) next.addEventListener(type, here, { capture: true, passive: true, signal });
				request = native;
				restore = () => {
					restore = () => undefined;
					try {
						if (next.requestAnimationFrame === paced) next.requestAnimationFrame = own;
						if (next.cancelAnimationFrame === unpaced) next.cancelAnimationFrame = cancel;
					} catch {
						/* the document is gone */
					}
				};
			} catch {
				/* the browser's own error page is another origin: nothing in it is paused */
			}
		},
		allow: (may) => {
			allowed = may;
			if (!may) wake();
		},
		stop: () => {
			off.abort();
			wake();
			restore();
			request = null;
		},
	};
}
