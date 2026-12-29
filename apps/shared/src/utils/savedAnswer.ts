// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * savedAnswer — one `answers` entry a page draws from what it keeps (a saved
 * Playground conversation, a trace), read through the SDK's one reader.
 *
 * The reader knows the two forms this release writes (the items form and the
 * turn entry) and refuses anything else, such as the string, JSON value or
 * older dump an earlier version wrote and a conversation or a trace kept. Such
 * an entry is never drawn as if it were the answer: the page shows
 * {@link EARLIER_ANSWER_NOTICE} in its place, and the rest of what it keeps
 * still draws.
 */

import { Answer } from 'rocketride';

/** The one line shown in place of an answer the reader refuses. */
export const EARLIER_ANSWER_NOTICE = 'This answer was saved by an earlier version of RocketRide and cannot be shown.';

/**
 * A kept `answers` entry as an Answer, or null when the reader refuses it: the
 * caller then shows {@link EARLIER_ANSWER_NOTICE} in its place.
 *
 * @param entry - The entry as kept.
 * @returns The Answer, or null.
 */
export function readSavedAnswer(entry: unknown): Answer | null {
	try {
		return Answer.fromEntry(entry);
	} catch {
		// Not an answer of this release: the caller says so in one line, never draws the entry as the answer
		return null;
	}
}
