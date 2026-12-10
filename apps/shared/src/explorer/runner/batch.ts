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
// EXPLORER RUNNER — BATCH (the control flow of running N statements)
// =============================================================================
//
// `runStatementBatch` is what a Run button does, with each language decision
// a hook and each state change pushed to a view. It imports no React, so its
// rules are tested against a fake session:
//
//   - statements are sent one at a time, in order;
//   - the first failure ends the batch, and the rest are `skipped`;
//   - once the batch's ticket stops being current (a newer run, Stop
//     waiting, the owner unmounting) nothing more is sent, and a late answer
//     or late failure is dropped: never shown, never recorded;
//   - each finished statement is recorded once.
// =============================================================================

import { isStaleError } from '../errors';
import type { IFailureNotice, IFailureState, IRunTarget, IRunTicket, IStatementRunBase } from './types';

/** The language decisions of one app's runner. */
export interface IBatchHooks<TRun extends IStatementRunBase, TResult, TNotice extends IFailureNotice = IFailureNotice> {
	/** The pending run for one target (the app adds its text field, kind and verb). */
	initRun(target: IRunTarget, index: number): TRun;
	/** Send it; throw for a failure, including one found in the answer. */
	execute(run: TRun, ticket: IRunTicket): Promise<TResult>;
	/** The settled fields for an answer (outcome, row count, the result). */
	settle(run: TRun, result: TResult, ms: number): Partial<TRun>;
	/** What a failure shows, from its message and the thrown value. */
	describeFailure(message: string, error: unknown): TNotice;
	/** Called once for every finished statement (rows, affected, error, abandoned). */
	record?(run: TRun): void;
	/** A statement failed. */
	onFailure?(notice: TNotice, run: TRun): void;
	/** Current time in ms (default `performance.now`). */
	now?(): number;
}

/** What a batch that ended normally hands its view. */
export interface IBatchEnd<TRun extends IStatementRunBase> {
	runs: TRun[];
	/** The last statement that returned rows, else the last that resolved; null when none did. */
	shown: TRun | null;
	/** Index of the failed statement, or -1. */
	failedAt: number;
}

/** Where the runner pushes each state change. */
export interface IBatchView<TRun extends IStatementRunBase, TNotice extends IFailureNotice = IFailureNotice> {
	started(runs: TRun[]): void;
	runs(runs: TRun[]): void;
	/** A statement was sent at `startedAt` (clock reading). */
	active(index: number, startedAt: number): void;
	failed(failure: IFailureState<TNotice>): void;
	/** The batch ended without being dropped. */
	finished(end: IBatchEnd<TRun>): void;
}

/** How a batch ended. */
export type BatchStatus = 'done' | 'dropped';

/**
 * Run statements in order, stopping at the first failure.
 *
 * @param targets - The statements, in order.
 * @param hooks - The app's decisions.
 * @param view - Where state changes go.
 * @param ticket - The batch's ticket; once it is not current the batch stops silently.
 * @returns How it ended.
 */
export async function runStatementBatch<TRun extends IStatementRunBase, TResult, TNotice extends IFailureNotice = IFailureNotice>(
	targets: IRunTarget[],
	hooks: IBatchHooks<TRun, TResult, TNotice>,
	view: IBatchView<TRun, TNotice>,
	ticket: IRunTicket,
): Promise<BatchStatus> {
	const now = hooks.now ?? ((): number => performance.now());
	const runs = targets.map((target, index) => hooks.initRun(target, index));
	view.started([...runs]);
	let failedAt = -1;

	for (let i = 0; i < runs.length; i++) {
		if (!ticket.isCurrent()) return 'dropped';
		runs[i] = { ...runs[i], outcome: 'running' };
		view.runs([...runs]);
		const started = now();
		view.active(i, started);

		try {
			const result = await hooks.execute(runs[i], ticket);
			if (!ticket.isCurrent()) return 'dropped';
			const ms = now() - started;
			runs[i] = { ...runs[i], ms, ...hooks.settle(runs[i], result, ms) };
			view.runs([...runs]);
			hooks.record?.(runs[i]);
		} catch (error) {
			// A superseded call's late failure is not this run's failure.
			if (!ticket.isCurrent() || isStaleError(error)) return 'dropped';
			const message = error instanceof Error ? error.message : String(error);
			const notice = hooks.describeFailure(message, error);
			runs[i] = { ...runs[i], outcome: 'error', error: message, ms: now() - started };
			for (let j = i + 1; j < runs.length; j++) runs[j] = { ...runs[j], outcome: 'skipped' };
			view.runs([...runs]);
			failedAt = i;
			view.failed({ notice, index: i });
			hooks.onFailure?.(notice, runs[i]);
			hooks.record?.(runs[i]);
			break;
		}
	}

	if (!ticket.isCurrent()) return 'dropped';
	const reversed = [...runs].reverse();
	const shown = reversed.find((run) => run.outcome === 'rows') ?? reversed.find((run) => run.outcome === 'affected') ?? null;
	view.finished({ runs, shown, failedAt });
	return 'done';
}

/**
 * Mark a batch the user stopped waiting for: the statement in flight becomes
 * `abandoned` (it may still be running), the unsent ones `skipped`.
 *
 * @param runs - The batch as last published.
 * @param elapsedMs - How long the statement in flight had waited.
 * @returns The new list, and the abandoned statement, if any.
 */
export function abandonRuns<TRun extends IStatementRunBase>(runs: readonly TRun[], elapsedMs: number): { runs: TRun[]; abandoned: TRun | null } {
	const next = runs.map((run): TRun => {
		if (run.outcome === 'running') return { ...run, outcome: 'abandoned', ms: elapsedMs };
		if (run.outcome === 'pending') return { ...run, outcome: 'skipped' };
		return run;
	});
	return { runs: next, abandoned: next.find((run) => run.outcome === 'abandoned') ?? null };
}
