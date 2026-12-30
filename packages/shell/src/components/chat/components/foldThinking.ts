// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * foldThinking — how the transcript look folds a turn's working rows.
 *
 * A turn's "thinking" rows (the model's thoughts) and "step" rows (one line per
 * wave of tool calls, "Read pipelines/x.pipe") fold into one group, drawn where
 * the first of them appears. The default look keeps its own fold in MessageList.
 */

import type { ChatMessage } from '../types';
import { STEP_ROW_TYPE } from '../turns/turnController';

/** A rendered thread item: one message, or a turn's folded working rows. */
export type FoldItem =
	| { kind: 'message'; message: ChatMessage }
	| {
			kind: 'thinking-group';
			/** The first folded row's id, so the group keeps its key while it grows. */
			id: number;
			messages: ChatMessage[];
			/** The row that ended the group (the turn's result or a thrown error); absent while the turn still runs. */
			closing?: ChatMessage;
			/** Its turn is over, with or without such a row. */
			ended?: true;
	  };

/** Whether a row is one the fold takes in. */
function isFolded(message: ChatMessage): boolean {
	return message.sender === 'status' && (message.sseType === 'thinking' || message.sseType === STEP_ROW_TYPE);
}

/** Whether a row ends the turn's group: it carries the turn's result (a card or its working time), or it is a thrown error. */
function closes(message: ChatMessage): boolean {
	return !!message.isError || (message.sender !== 'status' && message.sender !== 'user' && (message.card !== undefined || message.elapsedMs !== undefined));
}

/**
 * Folds each turn's thinking and step rows into one group, placed where the first of them appears. A group ends at the
 * row carrying the turn's result or at an error row. A user row ends it only once the turn has answered with a bot row:
 * a queued message the running turn took mid-way does not split the turn's steps.
 *
 * @param thread - the thread's rows, queued rows already cut off.
 * @returns The items in thread order.
 */
export function foldThinking(thread: readonly ChatMessage[]): FoldItem[] {
	const out: FoldItem[] = [];
	let group: Extract<FoldItem, { kind: 'thinking-group' }> | null = null;
	let answered = false;
	for (const message of thread) {
		if (isFolded(message)) {
			if (!group) out.push((group = { kind: 'thinking-group', id: message.id, messages: [] }));
			group.messages.push(message);
			continue;
		}
		out.push({ kind: 'message', message });
		if (!group) continue;
		if (closes(message) || (message.sender === 'user' && answered)) {
			if (closes(message)) group.closing = message;
			group.ended = true;
			group = null;
			answered = false;
		} else if (message.sender !== 'user' && message.sender !== 'status') {
			answered = true;
		}
	}
	return out;
}

/** One line in an open group: a step's label, or a thought shown as a muted note. */
export interface FoldEntry {
	readonly id: number;
	readonly kind: 'step' | 'note';
	readonly text: string;
	/** How many steps the line stands for (ChatMessage.times). */
	readonly times: number;
}

/**
 * The lines an open group shows, and how many of them are steps. Rows saved before step rows existed hold only
 * thoughts, so then each thought counts as a step.
 *
 * @param rows - the group's rows.
 * @returns The lines in order and the step count.
 */
export function foldEntries(rows: readonly ChatMessage[]): { entries: FoldEntry[]; steps: number } {
	const entries = rows.map((m): FoldEntry => ({ id: m.id, kind: m.sseType === STEP_ROW_TYPE ? 'step' : 'note', text: m.text, times: m.times ?? 1 }));
	const steps = entries.reduce((n, e) => (e.kind === 'step' ? n + e.times : n), 0);
	return { entries, steps: steps || entries.length };
}

/**
 * Cuts an open live group down to its last `keep` steps (and the notes after the first of them).
 *
 * @param entries - all the group's lines.
 * @param keep - how many steps to keep.
 * @returns The lines shown and how many steps were left out.
 */
export function lastSteps(entries: readonly FoldEntry[], keep: number): { shown: FoldEntry[]; earlier: number } {
	const kind = entries.some((e) => e.kind === 'step') ? 'step' : 'note';
	const at = entries.reduce<number[]>((acc, e, i) => (e.kind === kind ? [...acc, i] : acc), []);
	if (at.length <= keep) return { shown: [...entries], earlier: 0 };
	const from = at[at.length - keep];
	return { shown: entries.slice(from), earlier: entries.slice(0, from).reduce((n, e) => (e.kind === kind ? n + e.times : n), 0) };
}

/** A duration in whole seconds: "38s", "2m 40s"; at least "1s". */
function durationText(ms: number): string {
	const total = Math.max(1, Math.round(ms / 1000));
	return total < 60 ? `${total}s` : `${Math.floor(total / 60)}m ${total % 60}s`;
}

/**
 * The group's header words. Live: "Thinking for 12s · 4 steps" ("Thinking · 4 steps" without a start time). Done:
 * "Thought for 38s · 6 steps", or "6 steps" when the turn's working time was not kept.
 *
 * @param at.live - whether the turn is still running.
 * @param at.steps - the step count.
 * @param at.ms - the live time so far, or the finished turn's working time; absent when unknown.
 * @returns The header text.
 */
export function foldSummary({ live, steps, ms }: { live: boolean; steps: number; ms?: number }): string {
	const time = ms === undefined ? '' : durationText(ms);
	const head = live ? (time ? `Thinking for ${time}` : 'Thinking') : time ? `Thought for ${time}` : '';
	const count = steps <= 0 ? '' : steps === 1 ? '1 step' : `${steps} steps`;
	return [head, count].filter(Boolean).join(' · ') || 'Thought';
}
