// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer statement runner — statements go one at a time, the first failure
 * ends the batch, and a stale batch's answer never replaces a newer one.
 */

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { abandonRuns, runStatementBatch } from './batch';
import type { IBatchEnd, IBatchHooks, IBatchView } from './batch';
import { createRunTickets } from './types';
import type { IStatementRunBase } from './types';
import { attachRunnerLifetime } from './useStatementRunner';

interface Run extends IStatementRunBase {
	text: string;
	answer?: string;
}

/** A session whose answers are released by the test, one held call per text. */
function heldSession() {
	const held = new Map<string, { resolve: (v: string) => void; reject: (e: unknown) => void }>();
	const sent: string[] = [];
	const execute = (run: Run): Promise<string> => {
		sent.push(run.text);
		return new Promise((resolve, reject) => held.set(run.text, { resolve, reject }));
	};
	return { held, sent, execute };
}

/** Hooks and a view that log what the batch did. */
function harness(execute: (run: Run) => Promise<string>) {
	const log = { recorded: [] as string[], finished: [] as Array<IBatchEnd<Run>>, failed: [] as string[] };
	const hooks: IBatchHooks<Run, string> = {
		initRun: (target, index) => ({ index, kind: 'read', verb: 'MATCH', outcome: 'pending', text: target.text }),
		execute,
		settle: (_run, answer) => ({ outcome: 'rows', rowCount: 1, answer }),
		describeFailure: (message) => ({ headline: message, verbatim: message }),
		record: (run) => log.recorded.push(`${run.text}:${run.outcome}`),
		now: () => 0,
	};
	const view: IBatchView<Run> = {
		started: () => undefined,
		runs: () => undefined,
		active: () => undefined,
		failed: (state) => log.failed.push(`${state.index}:${state.notice.headline}`),
		finished: (end) => log.finished.push(end),
	};
	return { hooks, view, log };
}

/** Lets pending promise callbacks run. */
const settle = () => new Promise((resolve) => setImmediate(resolve));

describe('runStatementBatch', () => {
	it('sends one statement at a time and skips the rest after the first failure', async () => {
		const session = heldSession();
		const { hooks, view, log } = harness(session.execute);
		const done = runStatementBatch([{ text: 'a' }, { text: 'b' }, { text: 'c' }], hooks, view, createRunTickets().next());
		await settle();
		assert.deepEqual(session.sent, ['a']);
		session.held.get('a')!.resolve('A');
		await settle();
		assert.deepEqual(session.sent, ['a', 'b']);
		session.held.get('b')!.reject(new Error('b failed'));
		assert.equal(await done, 'done');
		assert.deepEqual(session.sent, ['a', 'b']);
		assert.deepEqual(log.failed, ['1:b failed']);
		assert.deepEqual(log.recorded, ['a:rows', 'b:error']);
		assert.deepEqual(log.finished[0].runs.map((run) => run.outcome), ['rows', 'error', 'skipped']);
		assert.equal(log.finished[0].shown?.answer, 'A');
	});

	it('drops an older run that answers after a newer one, so only the newer result is shown', async () => {
		const tickets = createRunTickets();
		const session = heldSession();
		const { hooks, view, log } = harness(session.execute);
		const older = runStatementBatch([{ text: 'old' }], hooks, view, tickets.next());
		const newer = runStatementBatch([{ text: 'new' }], hooks, view, tickets.next());
		await settle();
		session.held.get('new')!.resolve('NEW');
		assert.equal(await newer, 'done');
		session.held.get('old')!.resolve('OLD');
		assert.equal(await older, 'dropped');
		assert.deepEqual(log.finished.map((end) => end.shown?.answer), ['NEW']);
		assert.deepEqual(log.recorded, ['new:rows']);
	});

	it('drops a late failure of a run its owner made stale, and sends nothing after it', async () => {
		const tickets = createRunTickets();
		const detach = attachRunnerLifetime({ tickets, mounted: { current: false } });
		const session = heldSession();
		const { hooks, view, log } = harness(session.execute);
		const batch = runStatementBatch([{ text: 'a' }, { text: 'b' }], hooks, view, tickets.next());
		await settle();
		detach();
		session.held.get('a')!.reject(new Error('late'));
		assert.equal(await batch, 'dropped');
		assert.deepEqual(session.sent, ['a']);
		assert.deepEqual(log, { recorded: [], finished: [], failed: [] });
	});
});

describe('abandonRuns', () => {
	it('marks the statement in flight abandoned and the unsent ones skipped', () => {
		const base = { kind: 'read', verb: 'MATCH', text: '' };
		const { runs, abandoned } = abandonRuns<Run>(
			[{ ...base, index: 0, outcome: 'rows' }, { ...base, index: 1, outcome: 'running' }, { ...base, index: 2, outcome: 'pending' }],
			1500,
		);
		assert.deepEqual(runs.map((run) => run.outcome), ['rows', 'abandoned', 'skipped']);
		assert.equal(abandoned?.index, 1);
		assert.equal(abandoned?.ms, 1500);
	});
});
