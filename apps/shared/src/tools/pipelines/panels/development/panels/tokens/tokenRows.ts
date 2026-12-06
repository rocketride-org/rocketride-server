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

// =============================================================================
// USAGE (NOT CHARGED)
// =============================================================================

/** One measured figure of a usage row: a count, or a number of bytes. */
export interface UsagePart {
	/** What the figure is, e.g. "input", "cache read", "in". */
	name: string;
	/** The count (tokens of a model, or bytes moved). */
	count: number;
	/** True when the count is bytes, to be shown as a size. */
	bytes: boolean;
}

/** One row of the "Usage (not charged)" section: a provider's model, a provider's traffic, or a name the pane does not know. */
export interface UsageRow {
	/** Stable identity, for React keys. */
	id: string;
	/** What the row is called on screen. */
	label: string;
	/** Its figures, in a fixed order. */
	parts: UsagePart[];
}

/** The LLM counter kinds, in the order a row shows them, with their names on screen. */
const LLM_KINDS: ReadonlyArray<[string, string]> = [
	['input', 'input'],
	['output', 'output'],
	['cache_read', 'cache read'],
	['cache_write', 'cache write'],
];

/** The egress counter kinds, in the order a row shows them, with their names on screen. */
const EGRESS_KINDS: ReadonlyArray<[string, string]> = [
	['bytes_in', 'in'],
	['bytes_out', 'out'],
];

/**
 * The measured usage a status carries (`advisoryUsage`), grouped into the rows the pane shows (R520).
 *
 * The server sends counter names as the egress proxy names them:
 * `llm.<kind>:<provider>:<model>` (tokens a model read or wrote) and
 * `egress.<kind>:<provider>` (bytes sent and received). Each provider's
 * model is one row and each provider's traffic another; a name of any other
 * form is a row of its own, so nothing the server sends is hidden. These are
 * counts and bytes, never tokens charged: none of it is in the total.
 *
 * @param usage - A status body's `advisoryUsage` (absent from an older server).
 * @returns The model rows, then the traffic rows, then any other names, each group sorted by label; empty when nothing was measured.
 */
export function usageRows(usage: Record<string, number> | undefined): UsageRow[] {
	const models = new Map<string, { label: string; counts: Record<string, number> }>();
	const traffic = new Map<string, { label: string; counts: Record<string, number> }>();
	const others: UsageRow[] = [];
	for (const [name, count] of Object.entries(usage ?? {})) {
		// A figure that is not a positive count says nothing measured
		if (typeof count !== 'number' || !Number.isFinite(count) || count <= 0) continue;
		const llm = /^llm\.([a-z_]+):([^:]+):(.+)$/.exec(name);
		const egress = /^egress\.([a-z_]+):(.+)$/.exec(name);
		if (llm && LLM_KINDS.some(([kind]) => kind === llm[1])) {
			const key = `llm:${llm[2]}:${llm[3]}`;
			const row = models.get(key) ?? { label: `${llm[2]} · ${llm[3]}`, counts: {} };
			row.counts[llm[1]] = (row.counts[llm[1]] ?? 0) + count;
			models.set(key, row);
		} else if (egress && EGRESS_KINDS.some(([kind]) => kind === egress[1])) {
			const key = `egress:${egress[2]}`;
			const row = traffic.get(key) ?? { label: `${egress[2]} · data`, counts: {} };
			row.counts[egress[1]] = (row.counts[egress[1]] ?? 0) + count;
			traffic.set(key, row);
		} else {
			others.push({ id: `usage:${name}`, label: name, parts: [{ name: 'count', count, bytes: false }] });
		}
	}
	const grouped = (rows: Map<string, { label: string; counts: Record<string, number> }>, kinds: ReadonlyArray<[string, string]>, bytes: boolean): UsageRow[] =>
		[...rows.entries()]
			.map(([key, row]) => ({
				id: `usage:${key}`,
				label: row.label,
				parts: kinds.filter(([kind]) => row.counts[kind] !== undefined).map(([kind, shown]) => ({ name: shown, count: row.counts[kind], bytes })),
			}))
			.sort((a, b) => a.label.localeCompare(b.label));
	return [...grouped(models, LLM_KINDS, false), ...grouped(traffic, EGRESS_KINDS, true), ...others.sort((a, b) => a.label.localeCompare(b.label))];
}
