// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// PREVIEW FOCUS — an app in a preview has the keyboard only while the person is in it
// =============================================================================

/** What {@link keepKeyboard} answers. */
export interface KeyboardKeeper {
	/** Listens inside the app too: call with each document the preview loads (same-origin). */
	watch(app: Window | null): void;
	/** What the app had focused when the keyboard was last taken back: taking it clears the app's own `activeElement`. */
	held(): Element | null;
	/** How many times it was taken back: an app that focuses the same element again shows only here. */
	takes(): number;
	stop(): void;
}

/**
 * Gives the keyboard back when an app in a preview takes it by itself (a game that focuses its board as it
 * loads, and again after each reload), so the person's typing goes on where it was. The app keeps it when the
 * last thing the person did was in the app: a press inside it, the pointer moving onto a frame it embeds
 * (presses in there are not seen), or Tab into it.
 *
 * @param win - The window the preview lives in.
 * @param frame - The preview's iframe now, if any.
 */
export function keepKeyboard(win: Window, frame: () => HTMLIFrameElement | null): KeyboardKeeper {
	const doc = win.document;
	const off = new AbortController();
	const { signal } = off;
	let last: Element | null = doc.activeElement;
	let inApp = false;
	let held: Element | null = null;
	let takes = 0;
	const onFocus = (): void => {
		if (doc.activeElement?.tagName === 'IFRAME') return;
		last = doc.activeElement;
		inApp = false;
	};
	const onKey = (e: KeyboardEvent): void => void (inApp = e.key === 'Tab');
	const onPress = (): void => void (inApp = false);
	const onBlur = (): void => {
		const taken = frame();
		// aborted: an older browser ignores the listeners' signal
		if (signal.aborted || !taken || doc.activeElement !== taken || inApp) return;
		// step: after the event, once the browser has finished moving the focus
		win.setTimeout(() => {
			if (doc.activeElement !== taken || inApp) return;
			held = taken.contentDocument?.activeElement ?? null;
			takes++;
			(last as HTMLElement | null)?.focus?.({ preventScroll: true });
			// only when nothing took it: a blur also clears what is focused inside the app
			if (doc.activeElement === taken) taken.blur();
		}, 0);
	};
	doc.addEventListener('focusin', onFocus, { signal });
	doc.addEventListener('keydown', onKey, { capture: true, signal });
	doc.addEventListener('pointerdown', onPress, { capture: true, signal });
	win.addEventListener('blur', onBlur, { signal });
	return {
		watch: (app) => {
			try {
				app?.addEventListener('pointerdown', () => (inApp = true), { capture: true, signal });
				app?.addEventListener('pointerover', (e) => (e.target as Element).tagName === 'IFRAME' && (inApp = true), { capture: true, signal });
			} catch {
				/* the browser's own error page is another origin: nothing in it takes the keyboard */
			}
		},
		held: () => held,
		takes: () => takes,
		stop: () => off.abort(),
	};
}
