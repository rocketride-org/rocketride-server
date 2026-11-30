// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * What the sidebar's search lists (mockup r4, W3 and W5): your running Play
 * runs, your organization's agents narrowed by the term, the store's matches
 * once you type, and a typed address. Pure functions over plain data, so
 * node:test drives them directly; the component only fetches and draws.
 */

import { looksLikeAddress, matchesTerm, rungLabel } from 'shared/components/pipe-picker/pipePickerLogic';
import type { IPipeEntry } from 'shared/components/pipe-picker/pipePickerLogic';

// =============================================================================
// TYPES
// =============================================================================

/** One row the search can open. */
export interface OpenRow {
	/** Unique within the lists (the address, prefixed by its section). */
	key: string;
	/** The address the row opens: a source's for a Play run, else the pipe's. */
	address: string;
	/** The row's name. */
	name: string;
	/** The line under it (where it comes from). */
	line: string;
	/** Draw the name as an address (monospace). */
	mono?: boolean;
}

/** One section of the lists. */
export interface OpenSection {
	/** Its uppercase label. */
	label: string;
	/** Its rows, in order. */
	rows: OpenRow[];
	/** The muted line shown instead of rows (loading, nothing found), if any. */
	note?: string;
}

/** One task row, as `client.getTasks()` returns it (the fields read here). */
export interface TaskLike {
	address?: unknown;
	source?: unknown;
	runKind?: unknown;
}

/** The store search's latest answer, with the term it answers. */
export interface StoreAnswer {
	/** The term searched, as typed. */
	term: string;
	/** The store's matches for it. */
	entries: IPipeEntry[];
}

/** The row the user put the highlight on (an arrow key, the pointer), with the term it was put on under. */
export interface HighlightPick {
	/** The term in the field when the row was picked, as typed. */
	term: string;
	/** The picked row's key. */
	key: string;
}

// =============================================================================
// ROWS
// =============================================================================

/**
 * The pipe part of a source's address (`acme.claimsDesk.webhook_1` →
 * `acme.claimsDesk`).
 *
 * @param address - A source's address.
 * @returns The pipe's address, or the address itself when it names no source.
 */
export function pipeOf(address: string): string {
	const parts = address.split('.');
	return parts.length > 2 ? parts.slice(0, 2).join('.') : address;
}

/**
 * Your running Play runs: the dev runs among your tasks, one row per
 * address, narrowed by the term.
 *
 * @param tasks - `client.getTasks()`'s rows.
 * @param term - The search term ('' keeps every row).
 * @returns The rows.
 */
export function runningRows(tasks: ReadonlyArray<TaskLike>, term: string): OpenRow[] {
	const needle = term.trim().toLowerCase();
	const seen = new Set<string>();
	const out: OpenRow[] = [];
	for (const task of tasks) {
		if (task.runKind !== 'dev' || typeof task.address !== 'string' || !task.address) continue;
		if (seen.has(task.address)) continue;
		seen.add(task.address);
		if (needle && !task.address.toLowerCase().includes(needle)) continue;
		const source = typeof task.source === 'string' && task.source ? task.source : task.address.split('.').pop()!;
		out.push({ key: `run:${task.address}`, address: task.address, name: pipeOf(task.address), line: `${source} · your Play run`, mono: true });
	}
	return out;
}

/**
 * Pipe publications as rows, narrowed by the term.
 *
 * @param entries - The publications.
 * @param term - The search term ('' keeps every row).
 * @param prefix - The section's key prefix.
 * @param skip - Addresses already listed above, left out here.
 * @returns The rows.
 */
export function pipeRows(entries: ReadonlyArray<IPipeEntry>, term: string, prefix: string, skip: ReadonlySet<string> = new Set()): OpenRow[] {
	return entries.filter((entry) => !skip.has(entry.pipe) && matchesTerm(entry, term)).map((entry) => ({ key: `${prefix}:${entry.pipe}`, address: entry.pipe, name: entry.name, line: rungLabel(entry) }));
}

/**
 * The store's rows for the term in the field. An answer to another term
 * (the last search's, while the new one is out) gives none, so the
 * highlight and Enter never reach a match the field no longer asks for.
 *
 * @param answer - The store search's latest answer.
 * @param term - The search term in the field, as typed.
 * @param skip - Addresses already listed above, left out here.
 * @returns The rows.
 */
export function storeRows(answer: StoreAnswer, term: string, skip: ReadonlySet<string> = new Set()): OpenRow[] {
	// step: an answer to another term is not this term's: nothing of it is drawn
	if (answer.term !== term) return [];
	// step: the store already matched the term, so its entries are kept whole
	return pipeRows(answer.entries, '', 'store', skip);
}

/**
 * The typed address as a row, when the term has an address's shape.
 *
 * @param term - The search term.
 * @returns The row, or null.
 */
export function addressRow(term: string): OpenRow | null {
	const address = term.trim();
	return looksLikeAddress(address) ? { key: `addr:${address}`, address, name: address, line: 'Open this address', mono: true } : null;
}

// =============================================================================
// THE HIGHLIGHT
// =============================================================================

/**
 * Every row of the sections, in the order ↑ and ↓ walk them.
 *
 * @param sections - The sections.
 * @returns The rows.
 */
export function allRows(sections: ReadonlyArray<OpenSection>): OpenRow[] {
	return sections.flatMap((section) => section.rows);
}

/**
 * The highlight after an arrow key: it stops at the ends, and with no rows
 * there is none.
 *
 * @param index - The current highlight (-1 for none).
 * @param delta - +1 for ↓, -1 for ↑.
 * @param count - How many rows there are.
 * @returns The new highlight.
 */
export function moveHighlight(index: number, delta: number, count: number): number {
	if (count === 0) return -1;
	if (index < 0) return delta > 0 ? 0 : count - 1;
	return Math.min(count - 1, Math.max(0, index + delta));
}

/**
 * Where the highlight is, given the lists as they stand. A row picked under
 * the term in the field stays highlighted wherever the lists move it (a
 * store answer or a Play run that arrives after an arrow key adds rows
 * around it), so Enter opens the row the user chose. A new term, or a
 * picked row the lists no longer hold, starts again on the first row; an
 * empty field with nothing picked highlights nothing.
 *
 * @param rows - Every row, in the order the arrows walk them.
 * @param term - The search term in the field, as typed.
 * @param picked - The row last picked, if any.
 * @returns The highlight's index (-1 for none).
 */
export function highlightAt(rows: ReadonlyArray<OpenRow>, term: string, picked: HighlightPick | null): number {
	// step: the picked row, when it was picked under this term and the lists still hold it
	if (picked && picked.term === term) {
		const at = rows.findIndex((row) => row.key === picked.key);
		if (at >= 0) return at;
	}
	// step: otherwise a term starts on its first row, and an empty field highlights nothing
	return term.trim() && rows.length > 0 ? 0 : -1;
}
