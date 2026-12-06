// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

/**
 * The gate a RELAYED show() delivers through.
 *
 * A realm that reaches its DVR session through the shell's ops
 * (`client.log.streamShow`) gets the show's items on ONE channel per session
 * (`log.event.<sessionId>`). The channel outlives a show: items the broker
 * emitted for the show before (or for a play) can still be in flight when
 * the next show registers its handler. Delivered, they would append stale,
 * out-of-order events to the fold the new show just cleared, and break the
 * time-ordered lookups over it.
 *
 * So every show names itself: the realm sends a `showId` with the op, the
 * broker stamps it on each item it emits for that show, and this gate passes
 * only the items that carry its own id. An item of another show, of a play
 * (no id), or anything that is not an item never reaches the callback.
 */

import type { TaskShowItem } from './useTaskEvents';

/**
 * The handler for one relayed show's channel.
 *
 * @param showId - The id this show sent with `client.log.streamShow`.
 * @param cb - The show callback: one `{ snapshot }`, then `{ event }` items.
 * @returns The channel handler: passes this show's items to `cb`, drops the rest.
 */
export function showGate(showId: number, cb: (item: TaskShowItem) => void): (item: unknown) => void {
	return (item) => {
		if (item === null || typeof item !== 'object' || (item as { showId?: unknown }).showId !== showId) return;
		cb(item as TaskShowItem);
	};
}

/**
 * The handler for a relayed play()'s channel.
 *
 * A play's own items carry no id. What is still in flight from the show
 * before it depends on the play:
 *
 * - a positionless play is a RESUME of the delivery under way: the events
 *   the show it resumes had already delivered on the broker's side belong
 *   to the same fold, and the session's watermark is past them, so they
 *   pass (dropped, they would be lost);
 * - a play WITH a position starts a new delivery: those events are stale
 *   and never reach its callback.
 *
 * A snapshot is never a play's item.
 *
 * KNOWN LIMIT: because a play's items carry no id, a play WITH a position
 * cannot tell its own events from those an EARLIER PLAY still has in flight
 * on the broker's side; they pass. No pane makes that call today (every
 * play here is a resume, and a position is reached with show()). A caller
 * that needs it must first give plays an id on the op, as shows have.
 *
 * @param resumedShowId - The id of the show a positionless play resumes; null for a play with a position.
 * @param cb - The play callback: `{ event }` items.
 * @returns The channel handler.
 */
export function playGate(resumedShowId: number | null, cb: (item: { event: NonNullable<TaskShowItem['event']> }) => void): (item: unknown) => void {
	return (item) => {
		if (item === null || typeof item !== 'object') return;
		const { showId, event } = item as { showId?: unknown; event?: TaskShowItem['event'] };
		if (showId !== undefined && showId !== resumedShowId) return;
		if (!event) return;
		cb({ event });
	};
}
