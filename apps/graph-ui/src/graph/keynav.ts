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
// GRAPH — KEYBOARD MODEL (roving focus over the canvas, pure)
// =============================================================================
//
// One node on the canvas is tabbable at a time (the focused one):
//
//   Arrow keys    focus the connected node closest to that direction
//   Home / End    first / last node          PageUp / PageDown   previous / next node
//   Enter         open the inspector         Escape              close the inspector
//   ?             show these keys            Tab                 leave the canvas
//
// Home, End and the page keys walk the nodes in drawn order, so a node no
// relationship reaches can still be focused. Keys held with Ctrl, Meta or Alt
// are never handled, so browser and screen-reader shortcuts keep working.
// =============================================================================

import type { Point } from '../layout/gridFallback';
import type { IGraphModel } from './model';
import { neighborIds } from './model';
import type { GraphId } from './types';

/** What a key does. */
export type KeyAction = { type: 'focus'; id: GraphId } | { type: 'inspect'; id: GraphId } | { type: 'clear' } | { type: 'help' } | { type: 'none' };

/** The parts of a keyboard event the model reads. */
export interface IKeyInput {
	key: string;
	ctrlKey?: boolean;
	metaKey?: boolean;
	altKey?: boolean;
}

/** What the canvas knows when a key arrives. */
export interface IKeyContext {
	model: IGraphModel;
	/** Node centres by id (canvas units, y grows downwards). */
	positions: ReadonlyMap<GraphId, Point>;
	/** The node that has focus now, if any. */
	focusedId: GraphId | null;
}

/** An arrow key's direction (y grows downwards). */
const ARROWS: Readonly<Record<string, Point>> = {
	ArrowUp: { x: 0, y: -1 },
	ArrowDown: { x: 0, y: 1 },
	ArrowLeft: { x: -1, y: 0 },
	ArrowRight: { x: 1, y: 0 },
};

/** A neighbour must lie within this angle of the arrow's direction. */
const CONE_RADIANS = (80 * Math.PI) / 180;

/** The keys, for the help dialog. */
export const KEY_HELP: ReadonlyArray<{ keys: string; does: string }> = [
	{ keys: 'Arrow keys', does: 'Move focus to the connected node in that direction' },
	{ keys: 'Home, End, Page Up, Page Down', does: 'Move focus to the first, last, previous or next node' },
	{ keys: 'Enter', does: 'Open the inspector for the focused node' },
	{ keys: 'Escape', does: 'Close the inspector' },
	{ keys: '?', does: 'Show these keys' },
	{ keys: 'Tab', does: 'Leave the canvas' },
];

/**
 * What a key does on the canvas.
 *
 * @param context - The model, the positions and the focused node.
 * @param input - The key.
 * @returns The action (`none` when the key is not the canvas's).
 */
export function keyAction(context: IKeyContext, input: IKeyInput): KeyAction {
	if (input.ctrlKey || input.metaKey || input.altKey) return { type: 'none' };
	const { key } = input;
	if (key === '?') return { type: 'help' };
	if (key === 'Escape') return { type: 'clear' };
	const ids = [...context.model.nodes.keys()];
	if (ids.length === 0) return { type: 'none' };
	const current = context.focusedId !== null && context.model.nodes.has(context.focusedId) ? context.focusedId : null;

	if (key === 'Home') return { type: 'focus', id: ids[0] };
	if (key === 'End') return { type: 'focus', id: ids[ids.length - 1] };
	if (key === 'PageDown' || key === 'PageUp') {
		const forward = key === 'PageDown';
		if (current === null) return { type: 'focus', id: forward ? ids[0] : ids[ids.length - 1] };
		const at = ids.indexOf(current);
		return { type: 'focus', id: ids[(at + (forward ? 1 : ids.length - 1)) % ids.length] };
	}
	if (Object.hasOwn(ARROWS, key)) {
		if (current === null) return { type: 'focus', id: ids[0] };
		const next = nearestInDirection(context, current, ARROWS[key]);
		return next === null ? { type: 'none' } : { type: 'focus', id: next };
	}
	if (key === 'Enter' && current !== null) return { type: 'inspect', id: current };
	return { type: 'none' };
}

/**
 * The neighbour of a node closest to a direction, within a cone around it:
 * the smallest angle wins, and the nearer of two at the same angle.
 *
 * @param context - The model and positions.
 * @param from - The focused node.
 * @param direction - A unit direction.
 * @returns A neighbour id, or null when none lies that way.
 */
function nearestInDirection(context: IKeyContext, from: GraphId, direction: Point): GraphId | null {
	const origin = context.positions.get(from);
	if (!origin) return null;
	let best: GraphId | null = null;
	let bestScore = Infinity;
	for (const id of neighborIds(context.model, from)) {
		const at = context.positions.get(id);
		if (!at) continue;
		const dx = at.x - origin.x;
		const dy = at.y - origin.y;
		const length = Math.hypot(dx, dy);
		if (!(length > 1e-9)) continue;
		const angle = Math.acos(Math.max(-1, Math.min(1, (dx * direction.x + dy * direction.y) / length)));
		if (angle > CONE_RADIANS) continue;
		const score = angle * 1000 + length;
		if (score < bestScore) {
			bestScore = score;
			best = id;
		}
	}
	return best;
}

/**
 * Whether a focus change came from the keyboard, so the canvas moves DOM focus
 * to the node and centres it. A move is taken by the next focus change, which
 * clears it whatever it was. A move to the node already focused changes no
 * prop, so nothing would take it: it is due at once and never left pending.
 */
export class KeyboardMove {
	private pending: GraphId | null = null;

	/**
	 * Record a keyboard focus move.
	 *
	 * @param target - The node the key focuses.
	 * @param focusedId - The node focused now.
	 * @returns True when the target is already focused: move DOM focus now.
	 */
	request(target: GraphId, focusedId: GraphId | null): boolean {
		this.pending = target === focusedId ? null : target;
		return this.pending === null;
	}

	/**
	 * Take the pending move on a focus change.
	 *
	 * @param focusedId - The node focused now.
	 * @returns True when the keyboard asked for this node.
	 */
	take(focusedId: GraphId | null): boolean {
		const was = this.pending;
		this.pending = null;
		return was !== null && was === focusedId;
	}
}
