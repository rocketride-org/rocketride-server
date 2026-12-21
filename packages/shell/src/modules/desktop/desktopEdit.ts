// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// DESKTOP EDIT: what each change to the groups does, without React
// =============================================================================
//
// The logic behind useDesktopLayout. The Desktop shows the server's layout,
// or the person's own copy while a change of theirs is being saved. A change
// runs on the layout on screen and is sent at once; a refusal shows its
// sentence and sends nothing. A failed save puts the server's layout back
// with one message. Once the server's layout catches up with the last save
// (or passes it), and nothing is being saved, the own copy is dropped.
// There is no Undo.

import { COPY, isWritable, type EditResult, type LayoutDoc } from './groups';
import type { LayoutWrite, SaveOutcome } from './layoutSaver';

/** An edit: runs on the layout on screen. */
export type EditOp = (doc: LayoutDoc) => EditResult;

/** What the Desktop holds between saves. */
export interface EditState {
	/** The person's own copy while a change of theirs is unconfirmed; null shows the server's. */
	local: LayoutDoc | null;
	/** The rev the last landed save gave back. */
	savedRev: number | null;
	/** Whether a save is in flight. */
	busy: boolean;
}

/** The state before any change. */
export const EDIT_START: EditState = { local: null, savedRev: null, busy: false };

/** What one edit asks for: the new state, a write to send, a toast to show. */
export interface EditStep {
	state: EditState;
	/** The write to send, when the edit changed something. */
	send?: { layout: LayoutWrite; rev: number };
	/** The sentence to show, when there is one. */
	toast?: string;
	/** What the edit gave, for a caller that needs more of it. */
	result?: EditResult;
}

/**
 * The layout on screen.
 *
 * @param state - The edit state.
 * @param server - The server's layout.
 * @returns The own copy while there is one, else the server's.
 */
export function shownLayout(state: EditState, server: LayoutDoc | null): LayoutDoc | null {
	return state.local ?? server;
}

/**
 * Runs one edit on the layout on screen.
 *
 * @param state - The edit state.
 * @param server - The server's layout.
 * @param op - The edit.
 * @returns The new state, and the write and toast it asks for.
 */
export function applyEdit(state: EditState, server: LayoutDoc | null, op: EditOp): EditStep {
	const shown = shownLayout(state, server);
	if (!shown) return { state };
	const result = op(shown);
	if ('error' in result) return { state, toast: result.error, result };
	// Nothing changed, or a layout that may not be written: nothing is sent
	if (result.doc === shown || !isWritable(result.doc)) return { state, result };
	const rev = Math.max(state.savedRev ?? 0, server?.rev ?? 0);
	return {
		state: { ...state, local: result.doc, busy: true },
		send: { layout: { version: 1, groups: result.doc.groups }, rev },
		toast: result.text,
		result,
	};
}

/**
 * Drops the own copy once the server's layout has caught up with the last
 * save (or passed it) and nothing is being saved.
 *
 * @param state - The edit state.
 * @param server - The server's layout.
 * @returns The new state (the same one when nothing changes).
 */
export function reconcile(state: EditState, server: LayoutDoc | null): EditState {
	if (!state.local || state.busy) return state;
	if (!server || (state.savedRev !== null && (server.rev ?? 0) < state.savedRev)) return state;
	return { ...state, local: null };
}

/**
 * Takes the saver's outcome once it is idle.
 *
 * @param state - The edit state.
 * @param outcome - Saved or failed.
 * @param server - The server's layout.
 * @param rev - The newest rev, when saved.
 * @returns The new state, and the toast to show for a failure.
 */
export function settle(state: EditState, outcome: SaveOutcome, server: LayoutDoc | null, rev?: number): { state: EditState; toast?: string } {
	if (outcome === 'failed') return { state: { ...state, local: null, busy: false }, toast: COPY.saveFailed };
	return { state: reconcile({ ...state, savedRev: rev ?? state.savedRev, busy: false }, server) };
}
