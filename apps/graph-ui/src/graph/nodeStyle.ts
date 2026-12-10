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
// GRAPH — HOW A NODE IS DRAWN (caption, colour, size, legend)
// =============================================================================
//
// A node is drawn by its FIRST label, with that label's saved style
// (userData/styles.ts). An unset field follows the default: the colour slot
// comes from a stable hash of the label, so a label keeps its colour across
// queries; the size is M; the caption is the first name-like property, then
// the first label, then the id. A node with no label (a stub the reply did not
// list) is drawn in the neutral widget colour.
// =============================================================================

import { NODE_RADIUS } from './geometry';
import type { IGraphModel } from './model';
import type { GraphNode } from './types';
import { LABEL_COLORS } from '../userData/styles';
import type { LabelSize, LabelStyle } from '../userData/styles';

/** Property names tried, in order, when no caption was chosen (case ignored). */
export const DEFAULT_CAPTION_KEYS = ['name', 'title', 'label', 'caption', 'fullname', 'username', 'email', 'id', 'key'] as const;

/** Captions longer than this are cut with an ellipsis. */
export const CAPTION_MAX_CHARS = 28;

/** Fill of a node with no label. */
export const NEUTRAL_FILL = 'var(--rr-bg-widget)';

/** Circle diameter per size, in canvas units (M matches the layout's collision radius). */
const DIAMETERS: Record<LabelSize, number> = { S: 40, M: NODE_RADIUS * 2, L: 72 };

/** One legend entry. */
export interface ILegendEntry {
	/** The label ('' for nodes with none). */
	label: string;
	name: string;
	fill: string;
	count: number;
}

/**
 * The saved style of a label.
 *
 * @param styles - The connection's styles (a map with no prototype).
 * @param label - A label, or '' for none.
 * @returns The style, empty when none is saved.
 */
export function styleOf(styles: Readonly<Record<string, LabelStyle>>, label: string): LabelStyle {
	return label !== '' && Object.hasOwn(styles, label) ? styles[label] : {};
}

/** Text for a caption value, or null when the value does not make one. */
function captionText(value: unknown): string | null {
	if (typeof value === 'string') return value.trim() === '' ? null : value;
	if (typeof value === 'number' || typeof value === 'boolean') return String(value);
	return null;
}

/**
 * The caption a node shows.
 *
 * @param node - The node.
 * @param chosen - The property saved as its label's caption, if any.
 * @returns Single-line text of at most {@link CAPTION_MAX_CHARS} characters.
 */
export function captionOf(node: GraphNode, chosen?: string): string {
	const props = node.properties;
	let text = chosen !== undefined && Object.hasOwn(props, chosen) ? captionText(props[chosen]) : null;
	if (text === null) {
		const byLower = new Map(Object.keys(props).map((key) => [key.toLowerCase(), key] as const));
		for (const candidate of DEFAULT_CAPTION_KEYS) {
			const key = byLower.get(candidate);
			text = key === undefined ? null : captionText(props[key]);
			if (text !== null) break;
		}
	}
	const line = (text ?? node.labels[0] ?? node.id).replace(/\s+/g, ' ').trim() || node.id;
	return line.length > CAPTION_MAX_CHARS ? `${line.slice(0, CAPTION_MAX_CHARS - 1)}…` : line;
}

/**
 * The colour slot a label takes by default: a stable hash of its name.
 *
 * @param label - A label.
 * @returns An index into LABEL_COLORS.
 */
export function defaultSlot(label: string): number {
	let hash = 0x811c9dc5;
	for (let i = 0; i < label.length; i++) hash = Math.imul(hash ^ label.charCodeAt(i), 0x01000193);
	return (hash >>> 0) % LABEL_COLORS.length;
}

/**
 * The fill of a node with this first label.
 *
 * @param label - The first label, or '' for none.
 * @param style - The label's saved style.
 * @returns A CSS colour.
 */
export function fillOf(label: string, style: LabelStyle): string {
	if (label === '') return NEUTRAL_FILL;
	return `var(${LABEL_COLORS[style.slot ?? defaultSlot(label)].cssVar})`;
}

/**
 * The circle diameter for a size.
 *
 * @param size - The saved size, if any.
 * @returns Canvas units.
 */
export function diameterOf(size?: LabelSize): number {
	return DIAMETERS[size ?? 'M'];
}

/**
 * The legend of what is drawn: each first label with its fill and how many
 * drawn nodes carry it.
 *
 * @param model - The canvas model.
 * @param styles - The connection's styles.
 * @returns Entries, most nodes first, then by name.
 */
export function legendOf(model: Pick<IGraphModel, 'nodes'>, styles: Readonly<Record<string, LabelStyle>>): ILegendEntry[] {
	const counts = new Map<string, number>();
	for (const node of model.nodes.values()) {
		const label = node.labels[0] ?? '';
		counts.set(label, (counts.get(label) ?? 0) + 1);
	}
	return [...counts]
		.map(([label, count]) => ({ label, name: label === '' ? '(no label)' : label, fill: fillOf(label, styleOf(styles, label)), count }))
		.sort((a, b) => b.count - a.count || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
}
