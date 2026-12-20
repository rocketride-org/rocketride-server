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

// =============================================================================
// WAIT UNTIL — look again at the page only when it has changed
// =============================================================================
//
// A tour that waits for its screen does not poll: it checks once, then again
// only after the page has changed, at most once per interval. A page that
// sits still costs nothing, and a busy one (a chat streaming) costs one check
// per interval at most.

/** What the wait listens to; the page by default, a fake in tests. */
export interface WaitHost {
	/** Calls `onChange` whenever the page may have changed; returns the function that stops it. */
	watch: (onChange: () => void) => () => void;
	setTimeout: (cb: () => void, ms: number) => number;
	clearTimeout: (id: number) => void;
}

/** The page: DOM changes anywhere under body, a resize, a tab coming back into view. */
function pageHost(): WaitHost {
	return {
		watch: (onChange) => {
			const observer = new MutationObserver(onChange);
			observer.observe(document.body, { childList: true, subtree: true, attributes: true });
			window.addEventListener('resize', onChange);
			document.addEventListener('visibilitychange', onChange);
			return () => {
				observer.disconnect();
				window.removeEventListener('resize', onChange);
				document.removeEventListener('visibilitychange', onChange);
			};
		},
		setTimeout: (cb, ms) => window.setTimeout(cb, ms),
		clearTimeout: (id) => window.clearTimeout(id),
	};
}

/**
 * Runs `check` now, then after each change of the page, at most once per
 * `ms`, until it returns true.
 *
 * @param check - Returns true once the wait is over (it acts on that itself).
 * @param ms - The least time between two checks.
 * @param host - What to listen to; the page when omitted.
 * @returns The function that stops waiting.
 */
export function waitUntil(check: () => boolean, ms: number, host: WaitHost = pageHost()): () => void {
	if (check()) return () => undefined;
	let timer: number | null = null;
	let stopped = false;
	const unwatch = host.watch(() => {
		if (stopped || timer !== null) return;
		timer = host.setTimeout(() => {
			timer = null;
			if (!stopped && check()) stop();
		}, ms);
	});
	function stop(): void {
		stopped = true;
		unwatch();
		if (timer !== null) host.clearTimeout(timer);
		timer = null;
	}
	return stop;
}
