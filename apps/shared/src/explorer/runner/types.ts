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
// EXPLORER RUNNER — TYPES (what a batch of statements is made of)
// =============================================================================
//
// The rules every explorer's runner keeps, because of how a tool call runs:
//
//   1. One statement per call, in order. A batch that fails on statement 3
//      leaves 1 and 2 done and 4 onward not run.
//   2. There is no cancel. Stop waiting drops the late answer and marks the
//      statement abandoned: it may still be running on the node.
//   3. A newer run's answer is the only one shown: every batch holds a ticket
//      from one latest gate, and an older ticket's answer is dropped.
// =============================================================================

import { createLatestGate } from '../../utils/latestGate';
import type { StatementStripOutcome } from '../StatementStrip';

/** How one statement of a batch ended; the strip's outcomes. */
export type RunOutcome = StatementStripOutcome;

/** One statement to send. Positions are absent for text that has no place in the editor. */
export interface IRunTarget {
	text: string;
	/** One-based first line in the editor. */
	startLine?: number;
	/** One-based last line in the editor. */
	endLine?: number;
}

/** The part of a run the runner reads; an app's run type extends it with its text and result fields. */
export interface IStatementRunBase {
	/** Zero-based position in the batch. */
	index: number;
	/** What the statement is (the app's vocabulary, e.g. `read`). */
	kind: string;
	/** Leading keyword, for labels. */
	verb: string;
	startLine?: number;
	endLine?: number;
	outcome: RunOutcome;
	/** Rows returned, when the outcome is `rows`. */
	rowCount?: number;
	/** Rows changed, when the outcome is `affected`. */
	affected?: number;
	/** Round-trip milliseconds, once it answered or was abandoned. */
	ms?: number;
	/** The failure message, verbatim, when the outcome is `error`. */
	error?: string;
}

/** What a failed statement shows. */
export interface IFailureNotice {
	/** Banner headline. */
	headline: string;
	/** The full message, verbatim. */
	verbatim: string;
}

/** A failed statement and where in the batch it was. */
export interface IFailureState<TNotice extends IFailureNotice = IFailureNotice> {
	notice: TNotice;
	/** Zero-based index of the statement that failed. */
	index: number;
}

/** One batch's ticket: it stays current until a newer batch starts or the owner invalidates it. */
export interface IRunTicket {
	isCurrent(): boolean;
}

/** The tickets of one runner, on one latest gate. */
export interface IRunTickets {
	/** A ticket for a new batch; every earlier ticket stops being current. */
	next(): IRunTicket;
	/** Makes every ticket stale (Stop waiting, unmount). */
	invalidate(): void;
}

/**
 * The tickets of one runner, on a latest gate of its own (one per document,
 * so two documents' runs never supersede each other).
 *
 * @returns The tickets.
 */
export function createRunTickets(): IRunTickets {
	const gate = createLatestGate();
	return {
		next: () => {
			const ticket = gate.take();
			return { isCurrent: () => gate.isLatest(ticket) };
		},
		invalidate: () => {
			gate.take();
		},
	};
}
