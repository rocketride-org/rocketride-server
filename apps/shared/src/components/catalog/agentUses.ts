// MIT License
//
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
// WHAT THIS AGENT USES — the lines, from the version's record (pure)
// =============================================================================

/**
 * The server records, with each published version, what it uses: each node
 * that takes a connection, the connection's type and name, the settings the
 * connection may narrow and their stored values, whether the node is a
 * platform node, and on an app the pipeline file (`ConnectionUse`). The
 * publisher cannot write it. These functions turn that record into the
 * lines "What this agent uses" draws: one per connection (two nodes or two
 * pipeline files on one connection are one line), whether the reader has
 * it, and a line of its own for each node that is not a platform node,
 * since such a node receives the key itself.
 */

import type { ConnectionUse } from 'rocketride';
import { connectionWithType, findConnection } from 'shell';
import type { ConnectionPaneRequest, IConnection } from 'shell';

// =============================================================================
// TYPES
// =============================================================================

/** One connection the version uses. */
export interface IUseLine {
	/** Stable key: the type and the name. */
	key: string;
	/** The connection's name; '' for a node that names none. */
	name: string;
	/** The connection's type. */
	type: string;
	/** The type's label. */
	label: string;
	/** The words after the name: ` · <label>`, or ` connection` when the name is the label (the shell's `connectionWithType`); '' when it names none. */
	after: string;
	/** What for: each node's stored scoped settings in plain words ('model claude-sonnet-4-6'); none when no node stores one. */
	purposes: string[];
	/** On an app: the pipeline files that use it, in the record's order. */
	pipes: string[];
	/** Whether the reader's own lookup finds it; null while their connections are not known. */
	have: boolean | null;
}

/** One node that is not a platform node: it receives the key itself. */
export interface INodeLine {
	/** Stable key: the provider and the connection. */
	key: string;
	/** The line. */
	text: string;
}

/** What the section shows. */
export type UsesSection =
	/** The version records nothing. */
	| { state: 'not_recorded'; text: string }
	/** The version uses no connection. */
	| { state: 'empty'; text: string }
	/** The connections, then the nodes that receive a key themselves. */
	| { state: 'lines'; lines: IUseLine[]; nodes: INodeLine[] };

// =============================================================================
// CONSTANTS
// =============================================================================

/** The section's heading. */
export const USES_HEADING = 'What this agent uses';

/** The line under the heading: where the section comes from. */
export const USES_SOURCE = 'Added by RocketRide from the agent itself. The publisher cannot edit this part.';

// =============================================================================
// WORDS
// =============================================================================

/**
 * A stored value in plain words: text as it is, a list joined, a number or a flag as written.
 *
 * @param value - The value.
 * @returns The words.
 */
function valueWords(value: unknown): string {
	if (typeof value === 'string') return value;
	if (Array.isArray(value)) return value.map(valueWords).join(', ');
	if (value !== null && typeof value === 'object') return JSON.stringify(value);
	return String(value);
}

/**
 * Each scoped setting a node stores, in plain words: the setting's name, then its value.
 *
 * @param settings - The use's settings.
 * @returns One phrase per setting, in the record's order.
 */
export function settingWords(settings: Record<string, unknown>): string[] {
	return Object.entries(settings).map(([setting, value]) => `${setting.replace(/_/g, ' ')} ${valueWords(value)}`);
}

/**
 * Whether the reader has a connection, as the line says it.
 *
 * @param have - The line's `have`.
 * @returns 'you have one', 'you have none', or null while not known.
 */
export function haveWords(have: boolean | null): string | null {
	if (have === null) return null;
	return have ? 'you have one' : 'you have none';
}

/**
 * What adding the connection a line names asks the connection screen for:
 * one of its type, under its name when the agent's node names one.
 *
 * @param line - The line.
 * @returns The request.
 */
export function addRequestOf(line: Pick<IUseLine, 'type' | 'name'>): ConnectionPaneRequest {
	return { mode: 'add', type: line.type, ...(line.name ? { name: line.name } : {}) };
}

/**
 * The line of a node that is not a platform node.
 *
 * @param use - The use.
 * @returns The sentence.
 */
function nodeText(use: ConnectionUse): string {
	return `${use.provider}: a node written by the publisher; it receives the ${use.name ?? use.label} key itself.`;
}

// =============================================================================
// THE SECTION
// =============================================================================

/**
 * The section for a version's record.
 *
 * @param uses - The record (`AppManifestEntry.uses`); undefined when nothing was recorded.
 * @param connections - The connections the reader can see; null while not known.
 * @returns What the section shows.
 */
export function usesSectionOf(uses: ConnectionUse[] | undefined, connections: IConnection[] | null): UsesSection {
	if (!uses) return { state: 'not_recorded', text: 'What this agent uses was not recorded for this version.' };
	if (uses.length === 0) return { state: 'empty', text: 'This agent uses no connections.' };

	// Step 1: one line per connection (type and name; names ignore case), in the record's order
	const lines = new Map<string, IUseLine>();
	const nodes = new Map<string, INodeLine>();
	for (const use of uses) {
		const name = use.name ?? '';
		const key = `${use.type}\u0000${name.trim().replace(/ +/g, ' ').toLowerCase()}`;
		let line = lines.get(key);
		if (!line) {
			const after = name ? connectionWithType(name, use.label).after : '';
			line = { key, name, type: use.type, label: use.label, after, purposes: [], pipes: [], have: connections ? Boolean(findConnection(connections, use.type, use.name ?? undefined)) : null };
			lines.set(key, line);
		}

		// Step 2: what for, and which files, each once
		for (const words of settingWords(use.settings)) if (!line.purposes.includes(words)) line.purposes.push(words);
		if (use.pipe && !line.pipes.includes(use.pipe)) line.pipes.push(use.pipe);

		// Step 3: a node that is not a platform node, once per connection it takes
		if (!use.platformNode) {
			const nodeKey = `${use.provider}\u0000${key}`;
			if (!nodes.has(nodeKey)) nodes.set(nodeKey, { key: nodeKey, text: nodeText(use) });
		}
	}
	return { state: 'lines', lines: [...lines.values()], nodes: [...nodes.values()] };
}
