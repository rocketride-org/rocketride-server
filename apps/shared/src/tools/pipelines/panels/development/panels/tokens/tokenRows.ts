// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * What the Tokens pane shows of a status's token figures.
 *
 * The server's total is the sum of FIVE things: CPU usage, CPU memory, GPU
 * inference, GPU memory, and whatever custom counters a node reported
 * (`custom`, name -> tokens). The pane shows every one of them, so what it
 * shows always adds up to the total it shows: a total the pane cannot
 * account for reads as a charge nobody can explain.
 *
 * Pure functions, no React: the pane renders what these return.
 */

// =============================================================================
// TYPES
// =============================================================================

/** A status body's `tokens`, as the server sends it (every member optional: an older server sends fewer). */
export interface TokenData {
	/** CPU utilization tokens. */
	cpu_utilization?: number;
	/** CPU memory tokens. */
	cpu_memory?: number;
	/** GPU inference tokens (the time a model spent computing on the GPU). */
	gpu_inference?: number;
	/** GPU memory tokens. */
	gpu_memory?: number;
	/** Custom counters a node reported, converted to tokens: counter name -> tokens. */
	custom?: Record<string, number>;
	/** The sum of all of the above. */
	total?: number;
}

/** One figure the pane shows: a card, a bar, or both. */
export interface TokenRow {
	/** Stable identity, for React keys. */
	id: string;
	/** What the figure is called on screen. */
	label: string;
	/** The tokens; undefined when the server sent none for it. */
	value: number | undefined;
}

// =============================================================================
// THE ROWS
// =============================================================================

/**
 * The four figures every run has, in the order the pane shows them.
 *
 * @param tokens - A status body's tokens.
 * @returns One row per resource, each with whatever the server sent for it.
 */
export function resourceRows(tokens: TokenData): TokenRow[] {
	return [
		{ id: 'cpu_utilization', label: 'CPU Usage', value: tokens.cpu_utilization },
		{ id: 'cpu_memory', label: 'CPU Memory', value: tokens.cpu_memory },
		{ id: 'gpu_inference', label: 'GPU Inference', value: tokens.gpu_inference },
		{ id: 'gpu_memory', label: 'GPU Memory', value: tokens.gpu_memory },
	];
}

/**
 * The custom counters that hold anything, by name.
 *
 * Only a counter with tokens is shown: a node that declares a counter and
 * never charges it adds nothing to the total, and a row of zeros per
 * declared counter would bury the ones that did.
 *
 * @param tokens - A status body's tokens.
 * @returns One row per counter with a non-zero amount, sorted by name; empty when there is none.
 */
export function customRows(tokens: TokenData): TokenRow[] {
	return Object.entries(tokens.custom ?? {})
		.filter(([, value]) => typeof value === 'number' && Number.isFinite(value) && value !== 0)
		.sort(([a], [b]) => a.localeCompare(b))
		.map(([name, value]) => ({ id: `custom:${name}`, label: name, value }));
}
