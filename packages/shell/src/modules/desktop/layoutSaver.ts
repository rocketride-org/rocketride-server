// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// LAYOUT SAVER: one Desktop layout write at a time, the newest next
// =============================================================================
//
// Every change to the person's groups is saved at once. One write is in
// flight at a time; a change made while one is in flight waits, and only
// the newest waiting one is sent next, with the rev the write in flight
// gave back. A refused write (a stale rev, an invalid layout, no
// connection) drops what was waiting. No retry and no timer: the caller
// hears the outcome once the saver is idle again.

import type { LayoutGroup } from './groups';

/** What is written: the layout's version and its groups, nothing else. */
export interface LayoutWrite {
	version: 1;
	groups: LayoutGroup[];
}

/** Sends one write with the rev it was built from; gives the new rev. */
export type SendLayout = (layout: LayoutWrite, rev: number) => Promise<{ rev: number }>;

/** How the saver ended up once idle: saved (with the newest rev) or failed. */
export type SaveOutcome = 'saved' | 'failed';

/** The saver. */
export interface LayoutSaver {
	/**
	 * Saves a layout: sent now when nothing is in flight, else sent once the
	 * write in flight lands, unless a newer save replaces it first.
	 *
	 * @param layout - The layout to write.
	 * @param rev - The rev it was built from (used only when nothing is in flight).
	 */
	save(layout: LayoutWrite, rev: number): void;
}

/**
 * Makes a saver around one send function.
 *
 * @param send - Writes one layout.
 * @param onSettled - Called once the saver is idle: 'saved' with the newest rev, or 'failed'.
 * @returns The saver.
 */
export function createLayoutSaver(send: SendLayout, onSettled: (outcome: SaveOutcome, rev?: number) => void): LayoutSaver {
	let busy = false;
	let waiting: LayoutWrite | null = null;

	const run = (layout: LayoutWrite, rev: number): void => {
		busy = true;
		// A send that throws at once is a refused write too
		new Promise<{ rev: number }>((resolve) => resolve(send(layout, rev))).then(
			(result) => {
				const next = waiting;
				waiting = null;
				if (next) {
					run(next, result.rev);
					return;
				}
				busy = false;
				onSettled('saved', result.rev);
			},
			() => {
				busy = false;
				waiting = null;
				onSettled('failed');
			},
		);
	};

	return {
		save(layout, rev) {
			if (busy) waiting = layout;
			else run(layout, rev);
		},
	};
}
