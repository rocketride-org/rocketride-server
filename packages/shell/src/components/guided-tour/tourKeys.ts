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
// TOUR KEYS — what a key press does while a guided tour is open
// =============================================================================
//
// The tour is modal: while it is open, keys belong to it. Escape skips (a
// tour that cannot be skipped keeps it from the page and ignores it), the
// arrow keys travel between stops and Tab stays inside the tour's card. A key
// aimed at the page under the tour never reaches it: typing does nothing, and
// a control that reacts to arrows or Enter (a mode switch, a prompt box) is
// not set off behind the dim. A shortcut with Ctrl or Cmd still reaches the
// browser, only not the page.

/** The parts of a key press the decision reads. */
export interface ITourKey {
	key: string;
	ctrlKey?: boolean;
	metaKey?: boolean;
}

/**
 * What to do with a key press:
 *   close   skip the tour
 *   next    go to the next stop
 *   back    go to the previous stop
 *   tab     keep focus inside the tour's card
 *   pass    let it through (a key on the tour's own buttons, such as Enter)
 *   block   keep it from the page, but let the browser act on it (a shortcut)
 *   swallow keep it from the page and from the browser
 */
export type TourKeyAction = 'close' | 'next' | 'back' | 'tab' | 'pass' | 'block' | 'swallow';

/**
 * Decides what a key press does while the tour is open.
 *
 * @param e - The key press.
 * @param onStop - True on a stop, false on the welcome or finish card.
 * @param inside - True when the key was aimed at the tour's own card.
 * @param skippable - False when the tour cannot be skipped: Escape then does nothing.
 * @returns The action.
 */
export function tourKeyAction(e: ITourKey, onStop: boolean, inside: boolean, skippable = true): TourKeyAction {
	if (e.key === 'Escape') return skippable ? 'close' : 'swallow';
	if (onStop && e.key === 'ArrowRight') return 'next';
	if (onStop && e.key === 'ArrowLeft') return 'back';
	if (e.key === 'Tab') return 'tab';
	if (inside) return 'pass';
	return e.ctrlKey || e.metaKey ? 'block' : 'swallow';
}
