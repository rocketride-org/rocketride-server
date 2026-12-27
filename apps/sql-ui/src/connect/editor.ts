// =============================================================================
// MIT License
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
// CONNECT — EDITOR (what the database editor's save does, without React)
// =============================================================================
//
// The editor's save in steps a test can drive: the connection type a
// database node declares, one save at a time, one record id per editor
// session, and the editor closed only once the record's write is through.
// What the server's validation says of the node's connection is the shared
// `nodeSaveVerdictOf`, as the node screen reads it.
// =============================================================================

import type { SavedDatabase } from './savedDatabases';

// =============================================================================
// THE CONNECTION A DATABASE NODE TAKES
// =============================================================================

/**
 * Whether a value is a plain object.
 *
 * @param value - Any value.
 * @returns True for a non-array object.
 */
function isObject(value: unknown): value is Record<string, unknown> {
	return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * The connection type a full service definition declares in its
 * `credentials` block.
 *
 * @param service - The full service definition.
 * @returns The type, or undefined.
 */
export function credentialTypeOfService(service: unknown): string | undefined {
	if (!isObject(service) || !isObject(service.credentials)) return undefined;
	const type = service.credentials.type;
	return typeof type === 'string' && type.length > 0 ? type : undefined;
}

// =============================================================================
// SAVING
// =============================================================================

/**
 * The words of what a failed call threw.
 *
 * @param err - What it threw.
 * @returns Its message.
 */
function messageOf(err: unknown): string {
	return err instanceof Error ? err.message : String(err);
}

/**
 * Writes a record the editor saved, and only once the write is through
 * reports it saved and closes the editor. A rejected write keeps the editor
 * open with the error.
 *
 * @param commit - Writes the record: the owner realm's store write, whose promise settles with the write.
 * @param record - The record saved.
 * @param done - What happens next: the saved and close callbacks, and where an error is shown.
 * @returns True when the record was written and the editor closed.
 */
export async function commitThenFinish(
	commit: (db: SavedDatabase) => void | Promise<void>,
	record: SavedDatabase,
	done: { onSaved?: (saved: SavedDatabase) => void; onClose: () => void; onError: (message: string) => void },
): Promise<boolean> {
	try {
		await commit(record);
	} catch (err) {
		done.onError(`The database could not be saved to your workspace settings: ${messageOf(err)}`);
		return false;
	}
	done.onSaved?.(record);
	done.onClose();
	return true;
}

/**
 * Runs one editor save at a time. A Save pressed while a save is still
 * waiting on its write does nothing, so a second click never mints a second
 * record; a save that settles, written or refused, lets the next one run.
 *
 * @param inFlight - Whether a save is running, held across renders (a React ref).
 * @param setBusy - Shows the save as running (the editor's `saving` state).
 * @param save - The save itself.
 * @returns True when this call ran the save; false when one was already running.
 */
export async function runOneSave(inFlight: { current: boolean }, setBusy: (busy: boolean) => void, save: () => Promise<void>): Promise<boolean> {
	if (inFlight.current) return false;
	inFlight.current = true;
	setBusy(true);
	try {
		await save();
	} finally {
		inFlight.current = false;
		setBusy(false);
	}
	return true;
}

/**
 * The id an editor saves its record under. An edited record keeps its own,
 * and so does an outdated record being set up again; a new one gets one id
 * for the whole editor session, so a save retried after an uncertain outcome
 * (the owner realm did not answer in time, its write perhaps still landing)
 * replaces the record a first write may have made, and never adds a second.
 *
 * @param held - The session's id for a new record, held across renders (a React ref); null until the first save.
 * @param editingId - The edited or outdated record's id, or undefined for a new record.
 * @param mint - Makes a new id.
 * @returns The id to save under.
 */
export function sessionRecordId(held: { current: string | null }, editingId: string | undefined, mint: () => string): string {
	if (editingId) return editingId;
	held.current ??= mint();
	return held.current;
}
