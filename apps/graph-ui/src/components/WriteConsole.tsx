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
// WRITE CONSOLE — the editor's Cypher sent to the node's `execute` tool
// =============================================================================
//
// Every statement is confirmed first: the app does not classify Cypher, so a
// read sent here is asked about too. Runs go through the shared statement
// runner with graph/writeConfig.ts hooks, never superseded; QueryView holds
// that runner (useWriteRunner) above its connection gate, so a write dropped by
// a reconnect still says so, and a write that answers, fails or is dropped
// with the drawer closed opens it again. Once the node
// refuses `execute`, the button is disabled with the node's sentence until
// Try again; that is the app's memory of the refusal, not a permission check.
// Writes are not recorded in History.
// =============================================================================

import React, { useEffect, useState } from 'react';
import type { CSSProperties } from 'react';
import { Banner, Button, ConfirmDialog, DetailPanel, Section } from 'shell';
import { announce, clearExecuteOff, gatedControl, isExecuteRefusal, useExecuteGate, useStatementRunner } from 'shared/explorer';
import type { IStatementRunner } from 'shared/explorer';
import type { CypherDialect, GraphEndpoint, GraphSession } from '../connect';
import type { IGraphFailureNotice } from '../graph/runConfig';
import { requestWrite, writeRunHooks, writeSummary } from '../graph/writeConfig';
import type { IWriteRun } from '../graph/writeConfig';

/** Returned rows shown as JSON. */
const SHOWN_ROWS = 50;

const styles = {
	block: { display: 'flex', flexDirection: 'column', gap: 8, paddingBottom: 12 } as CSSProperties,
	actions: { display: 'flex', flexWrap: 'wrap', gap: 6 } as CSSProperties,
	code: { margin: 0, maxHeight: 240, overflow: 'auto', fontFamily: 'var(--rr-font-mono, monospace)', fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-word' } as CSSProperties,
	meta: { fontSize: 11.5, lineHeight: 1.5, color: 'var(--rr-text-secondary)' } as CSSProperties,
};

/** The write runner of one connection. */
export type WriteRunner = IStatementRunner<IWriteRun, IGraphFailureNotice>;

/**
 * The write runner, for a view that outlives the drawer across reconnects.
 *
 * @param session - The connection's session, or null while not connected.
 * @param key - The endpoint key whose execute gate a refusal closes.
 * @param dialect - The node's dialect, which says whether its affected count is real.
 * @param onSettled - Fired when a write answers, fails or is dropped, so the view can open the drawer that shows it.
 * @returns The runner.
 */
export function useWriteRunner(session: GraphSession | null, key: string, dialect: CypherDialect | null, onSettled: () => void): WriteRunner {
	const runner = useStatementRunner({
		...writeRunHooks(session, key),
		onFinished: (end) => {
			if (end.shown) announce(`The write finished: ${writeSummary(end.shown, dialect)}`);
			onSettled();
		},
	});
	// A new session drops the old one's call, so its answer is never shown.
	const { dropRun } = runner;
	useEffect(() => () => dropRun('The connection changed, so the answer to the last write was dropped. The statement may still have run on the node.'), [session, dropRun]);
	// A dropped write opens the drawer too, so its "may still have run" notice is seen.
	// Keyed on the drop alone: a new onSettled each render must not reopen a drawer the user closed.
	const dropped = runner.abandonNotice !== null;
	// eslint-disable-next-line react-hooks/exhaustive-deps
	useEffect(() => { if (dropped) onSettled(); }, [dropped]);
	return runner;
}

/** Props for the {@link WriteConsole} component. */
export interface WriteConsoleProps {
	/** The connection's write runner ({@link useWriteRunner}). */
	runner: WriteRunner;
	/** The connection; its key holds the execute gate. */
	endpoint: GraphEndpoint;
	/** The node's dialect, which says whether its affected count is real. */
	dialect: CypherDialect | null;
	/** Whether the drawer is open. */
	open: boolean;
	/** Fired when the user dismisses the drawer. */
	onClose: () => void;
	/** The editor's text, the statement a write sends. */
	editorText: string;
}

/**
 * The write drawer for one connection.
 *
 * @param props - {@link WriteConsoleProps}.
 * @returns The drawer.
 */
export const WriteConsole: React.FC<WriteConsoleProps> = ({ runner, endpoint, dialect, open, onClose, editorText }) => {
	const gate = useExecuteGate(endpoint.key);
	// The statement waiting on the confirm prompt, and how to answer it.
	const [ask, setAsk] = useState<{ cypher: string; answer: (ok: boolean) => void } | null>(null);

	const confirm = (cypher: string): Promise<boolean> => new Promise((resolve) => setAsk({ cypher, answer: resolve }));
	const answer = (ok: boolean): void => {
		ask?.answer(ok);
		setAsk(null);
	};
	const failure = runner.failure?.notice ?? null;
	const shown = runner.selectedRun !== null ? (runner.runs[runner.selectedRun] ?? null) : null;
	const rows = shown?.reply?.rows ?? [];

	return (
		<>
			<DetailPanel open={open} onClose={onClose} modeless width={440} persistKey="graphWriteWidth" title="Write" subtitle={`${endpoint.nodeName} · execute`}>
				<div style={styles.block}>
					<span style={styles.meta}>
						The editor&apos;s statement goes to the node&apos;s <code>execute</code> tool, which skips the read-only check, runs at once and commits on its own; it cannot be cancelled here. The node refuses it unless its <code>allow_execute</code> setting is on.
					</span>
					{editorText.trim() ? <pre style={styles.code}>{editorText}</pre> : <span style={styles.meta}>The editor is empty.</span>}
					<div style={styles.actions}>
						<Button variant="danger" onClick={() => void requestWrite(endpoint.key, editorText, confirm, runner.runTargets)} {...gatedControl(gate, !editorText.trim() || runner.running)}>
							{runner.running ? 'Running…' : 'Run as write…'}
						</Button>
						{runner.inFlight && (
							<Button variant="ghost" title="Stop waiting for the answer. This does not cancel the statement on the node." onClick={runner.stopWaiting}>
								Stop waiting
							</Button>
						)}
					</div>
				</div>
				{gate.off && (
					<Banner variant="warning">
						{gate.reason}{' '}
						<Button variant="ghost" small title="Allow a write again; the next one shows whether execute is still off" onClick={() => clearExecuteOff(endpoint.key)}>
							Try again
						</Button>
					</Banner>
				)}
				{/* A refusal is the gate's to show: its banner while off, nothing after Try again. */}
				{failure && !isExecuteRefusal(failure.verbatim) && (
					<Banner variant="error">
						{failure.headline}
						{failure.verbatim !== failure.headline && <pre style={styles.code}>{failure.verbatim}</pre>}
					</Banner>
				)}
				{runner.abandonNotice && <Banner variant="warning">{runner.abandonNotice}</Banner>}
				{shown?.reply && (
					<Section label={writeSummary(shown, dialect)}>
						<pre style={styles.code}>{shown.cypher}</pre>
						{shown.reply.truncated && <Banner variant="warning">The write is saved. It returned more rows than the node&apos;s cap, so only the first are shown.</Banner>}
						{rows.length > SHOWN_ROWS && (
							<span style={styles.meta}>
								First {SHOWN_ROWS} of {rows.length} rows.
							</span>
						)}
						{rows.length > 0 && <pre style={styles.code}>{JSON.stringify(rows.slice(0, SHOWN_ROWS), null, 2)}</pre>}
					</Section>
				)}
			</DetailPanel>

			{ask && (
				<ConfirmDialog
					title="Run this as a write?"
					destructive
					message={
						<>
							<div>This goes to the node&apos;s execute tool, which skips the read-only check.</div>
							<pre style={styles.code}>{ask.cypher}</pre>
							<div>It runs immediately and commits on its own.</div>
						</>
					}
					confirmLabel="Run write"
					onConfirm={() => answer(true)}
					onCancel={() => answer(false)}
				/>
			)}
		</>
	);
};
