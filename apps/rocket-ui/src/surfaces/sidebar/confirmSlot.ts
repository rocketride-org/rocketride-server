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
// CONFIRM SLOT — the one confirmation the sidebar's dialog is waiting on
// =============================================================================
//
// The sidebar shows one confirm dialog at a time; the caller that opened it
// awaits a promise whose resolver waits here until a choice settles it. A
// second confirmation (a refused Play's connections offer over an open Delete)
// replaces the dialog, and the first caller must still get an answer, or it
// waits forever and its action is dropped without a word.
// =============================================================================

/** The resolver of a pending confirmation: true for the confirm choice, false for cancel. */
export type ConfirmResolver = (confirmed: boolean) => void;

/** Where the pending confirmation's resolver waits (a React ref has this shape). */
export interface IConfirmSlot {
	/** The pending resolver, or null when no dialog is up. */
	current: ConfirmResolver | null;
}

/**
 * Make `next` the pending confirmation, answering the one it displaces as
 * cancelled, so that caller settles instead of waiting forever.
 *
 * @param slot - Where the pending resolver waits.
 * @param next - The new confirmation's resolver.
 */
export function holdConfirm(slot: IConfirmSlot, next: ConfirmResolver): void {
	// Step 1: a displaced confirmation is answered as cancelled: its action does not run
	const displaced = slot.current;
	slot.current = next;
	displaced?.(false);
}
