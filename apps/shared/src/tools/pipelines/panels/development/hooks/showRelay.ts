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
