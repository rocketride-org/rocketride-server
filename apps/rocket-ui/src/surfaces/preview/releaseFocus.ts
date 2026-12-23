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
	let last: Element | null = doc.activeElement;
	let inApp = false;
	const onFocus = (): void => {
		if (doc.activeElement?.tagName === 'IFRAME') return;
		last = doc.activeElement;
		inApp = false;
	};
	const onKey = (e: KeyboardEvent): void => void (inApp = e.key === 'Tab');
	const onPress = (): void => void (inApp = false);
	const onBlur = (): void => {
		const taken = frame();
		if (!taken || doc.activeElement !== taken || inApp) return;
		// step: after the event, once the browser has finished moving the focus
		win.setTimeout(() => {
			if (doc.activeElement !== taken || inApp) return;
			(last as HTMLElement | null)?.focus?.({ preventScroll: true });
			// only when nothing took it: a blur also clears what is focused inside the app
			if (doc.activeElement === taken) taken.blur();
		}, 0);
	};
	doc.addEventListener('focusin', onFocus);
	doc.addEventListener('keydown', onKey, true);
	doc.addEventListener('pointerdown', onPress, true);
	win.addEventListener('blur', onBlur);
	return {
		watch: (app) => {
			try {
				app?.addEventListener('pointerdown', () => (inApp = true), true);
				app?.addEventListener('pointerover', (e) => (e.target as Element).tagName === 'IFRAME' && (inApp = true), true);
			} catch {
				/* the browser's own error page is another origin: nothing in it takes the keyboard */
			}
		},
		stop: () => {
			doc.removeEventListener('focusin', onFocus);
			doc.removeEventListener('keydown', onKey, true);
			doc.removeEventListener('pointerdown', onPress, true);
			win.removeEventListener('blur', onBlur);
		},
	};
}
