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
// EXPLORER RUNNER — useStatementRunner (the batch, as React state)
// =============================================================================
//
// A thin binding of runStatementBatch to component state; the rules live in
// batch.ts and are tested there. This file owns the runner's tickets (one
// latest gate per instance), the clock reading of the statement in flight,
// and a mounted flag that gates `record`. A run started while a batch runs
// is ignored, unless the app opts into `supersede` (safe only for reads):
// then the batch in progress is dropped, its statement in flight marked
// abandoned and its late answer never shown, and the newer run starts. Stop
// waiting and `dropRun` drop it the same way. The hooks are read from a ref
// at call time, so a run uses the app's current decisions.
// =============================================================================

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { abandonRuns, runStatementBatch } from './batch';
import type { IBatchEnd, IBatchHooks, IBatchView } from './batch';
import { createRunTickets } from './types';
import type { IFailureNotice, IFailureState, IRunTarget, IRunTickets, IStatementRunBase } from './types';

/** What an app gives the runner on top of the batch hooks. */
export interface IStatementRunnerConfig<TRun extends IStatementRunBase, TResult, TNotice extends IFailureNotice = IFailureNotice> extends IBatchHooks<TRun, TResult, TNotice> {
	/** Whether a run may start now. Default: always. */
	canRun?(): boolean;
	/**
	 * A run started while a batch runs replaces it (the batch's late answer is
	 * dropped) instead of being ignored. Only for statements that cannot write:
	 * the replaced statement may still finish on the node. Default false.
	 */
	supersede?: boolean;
	/** The app's reset when a batch starts. */
	onStart?(): void;
	/** The app's reaction when a batch ends without being dropped. */
	onFinished?(end: IBatchEnd<TRun>): void;
	/** The user stopped waiting. */
	onStopped?(): void;
}

/** What the runner exposes. */
export interface IStatementRunner<TRun extends IStatementRunBase, TNotice extends IFailureNotice = IFailureNotice> {
	/** The last batch's statements, in order. */
	runs: TRun[];
	/** Whether a batch is running. */
	running: boolean;
	/** Whether a statement has been sent and not answered (Stop waiting applies). */
	inFlight: boolean;
	/** Index of the statement whose result is shown, or null. */
	selectedRun: number | null;
	setSelectedRun(index: number | null): void;
	/** The failure, if the last batch ended in one. */
	failure: IFailureState<TNotice> | null;
	/** The Stop waiting sentence, if the user stopped. */
	abandonNotice: string | null;
	/** Run statements in order, stopping at the first failure; while a batch runs, ignored or (with `supersede`) replacing it. */
	runTargets(targets: IRunTarget[]): Promise<void>;
	/** Stop waiting for the statement in flight; it is not cancelled on the node. */
	stopWaiting(): void;
	/** Drop the batch in progress for a reason that is not the user's (a session change), shown as `notice`. */
	dropRun(notice: string): void;
}

/** What the runner's owner holds while it is mounted. */
export interface IRunnerLifetime {
	tickets: IRunTickets;
	/** Whether the owner is mounted (gates `record`). */
	mounted: { current: boolean };
}

/**
 * The runner's mount effect. Sets the mounted flag on every setup (React
 * StrictMode runs setup, cleanup and setup again on one instance); the
 * cleanup makes the batch in progress stale, so nothing more is sent and its
 * late answer is dropped.
 *
 * @param lifetime - The runner's refs.
 * @returns The cleanup.
 */
export function attachRunnerLifetime(lifetime: IRunnerLifetime): () => void {
	lifetime.mounted.current = true;
	return () => {
		lifetime.mounted.current = false;
		lifetime.tickets.invalidate();
	};
}

/**
 * The Stop waiting sentence.
 *
 * @param ms - How long the statement had waited.
 * @returns The sentence.
 */
function formatAbandonNotice(ms: number): string {
	return `Stopped waiting after ${(ms / 1000).toFixed(1)} s. The statement may still be running on the node; this tool cannot cancel it.`;
}

/**
 * Run batches of statements as React state.
 *
 * @param config - The app's decisions.
 * @returns The runner's state and actions.
 */
export function useStatementRunner<TRun extends IStatementRunBase, TResult, TNotice extends IFailureNotice = IFailureNotice>(
	config: IStatementRunnerConfig<TRun, TResult, TNotice>,
): IStatementRunner<TRun, TNotice> {
	const [running, setRunning] = useState(false);
	const [runs, setRuns] = useState<TRun[]>([]);
	const [selectedRun, setSelectedRun] = useState<number | null>(null);
	const [failure, setFailure] = useState<IFailureState<TNotice> | null>(null);
	const [abandonNotice, setAbandonNotice] = useState<string | null>(null);

	const configRef = useRef(config);
	// After commit, so a render React discards never changes the config a run reads.
	useLayoutEffect(() => {
		configRef.current = config;
	});
	const [tickets] = useState(createRunTickets);
	const runningRef = useRef(false);
	const startedAtRef = useRef(0);
	const runsRef = useRef<TRun[]>([]);
	const mountedRef = useRef(true);

	useEffect(() => attachRunnerLifetime({ tickets, mounted: mountedRef }), [tickets]);

	const publishRuns = useCallback((next: TRun[]): void => {
		runsRef.current = next;
		setRuns(next);
	}, []);

	// A closed document records nothing.
	const record = useCallback((run: TRun): void => {
		if (mountedRef.current) configRef.current.record?.(run);
	}, []);

	/**
	 * Release the runner, marking the statement in flight abandoned.
	 *
	 * @returns How long that statement had waited.
	 */
	const release = useCallback((): number => {
		const cfg = configRef.current;
		runningRef.current = false;
		setRunning(false);
		const ms = (cfg.now ?? ((): number => performance.now()))() - startedAtRef.current;
		const { runs: next, abandoned } = abandonRuns(runsRef.current, ms);
		publishRuns(next);
		if (abandoned) record(abandoned);
		return ms;
	}, [publishRuns, record]);

	const runTargets = useCallback(async (targets: IRunTarget[]): Promise<void> => {
		const cfg = configRef.current;
		if (cfg.canRun !== undefined && !cfg.canRun()) return;
		if (targets.length === 0) return;
		if (runningRef.current) {
			if (!cfg.supersede) return;
			// The batch in progress goes stale: nothing more is sent and its late answer is dropped.
			tickets.invalidate();
			release();
		}

		const ticket = tickets.next();
		const view: IBatchView<TRun, TNotice> = {
			started: (list) => {
				runningRef.current = true;
				setRunning(true);
				setFailure(null);
				setAbandonNotice(null);
				setSelectedRun(null);
				cfg.onStart?.();
				publishRuns(list);
			},
			runs: publishRuns,
			active: (_index, startedAt) => {
				startedAtRef.current = startedAt;
			},
			failed: setFailure,
			finished: (end) => {
				runningRef.current = false;
				setRunning(false);
				setSelectedRun(end.shown ? end.shown.index : null);
				cfg.onFinished?.(end);
			},
		};

		try {
			await runStatementBatch(targets, { ...cfg, record }, view, ticket);
		} finally {
			// Dropped on a stale marker, or a hook threw, while still current:
			// release the runner so it is not busy until a remount.
			if (ticket.isCurrent() && runningRef.current) release();
		}
	}, [tickets, publishRuns, record, release]);

	/**
	 * Drop the batch in progress and show a notice.
	 *
	 * @param notice - The sentence, from how long the statement had waited.
	 * @returns Whether a batch was dropped.
	 */
	const abandon = useCallback((notice: (ms: number) => string): boolean => {
		if (!runningRef.current) return false;
		tickets.invalidate();
		setAbandonNotice(notice(release()));
		return true;
	}, [tickets, release]);

	const stopWaiting = useCallback((): void => {
		if (abandon(formatAbandonNotice)) configRef.current.onStopped?.();
	}, [abandon]);

	const dropRun = useCallback((notice: string): void => {
		abandon(() => notice);
	}, [abandon]);

	const inFlight = runs.some((run) => run.outcome === 'running');
	return { runs, running, inFlight, selectedRun, setSelectedRun, failure, abandonNotice, runTargets, stopWaiting, dropRun };
}
