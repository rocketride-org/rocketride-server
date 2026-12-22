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

import type { DesktopLayout } from 'rocketride';

/** What is written: the layout's version and its groups, nothing else. */
export type LayoutWrite = Pick<DesktopLayout, 'version' | 'groups'>;

/** Sends one write with the rev it was built from; gives the new rev. */
export type SendLayout = (layout: LayoutWrite, rev: number) => Promise<{ rev: number }>;

/** How the saver ended up once idle: saved (with the newest rev) or failed. */
export type SaveOutcome = 'saved' | 'failed';

/**
 * Makes a saver around one send function.
 *
 * @param send - Writes one layout.
 * @param onSettled - Called once the saver is idle: 'saved' with the newest rev, or 'failed'.
 * @returns The saver.
 */
export function createLayoutSaver(send: SendLayout, onSettled: (outcome: SaveOutcome, rev?: number) => void): { save(layout: LayoutWrite, rev: number): void } {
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
		// Sent now when nothing is in flight, else once the write in flight lands, unless a newer save replaces it first
		save(layout, rev) {
			if (busy) waiting = layout;
			else run(layout, rev);
		},
	};
}
