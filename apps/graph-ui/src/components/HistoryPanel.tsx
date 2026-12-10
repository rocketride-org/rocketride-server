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
// HISTORY PANEL — the runs kept for one connection: open, delete, clear
// =============================================================================
//
// Reads and writes go through userData/history.ts; the store writes while the
// app-level HistoryPrefsBridge is mounted. Opening an entry only puts its
// Cypher in the editor; nothing here runs a query.
// =============================================================================

import React, { useState } from 'react';
import type { CSSProperties } from 'react';
import { Button, ConfirmDialog, DetailPanel, EmptyState, Section } from 'shell';
import { announce } from 'shared/explorer';
import type { GraphEndpoint } from '../connect';
import { clearForKey, entrySummary, historyCutText, removeEntry, setRecording, useHistory, useRecording } from '../userData/history';

/** Where history is stored, said plainly. */
const PRIVACY_NOTICE = 'Saved in your RocketRide workspace file on the server, not in this browser. Queries are stored as typed, including literal values, never their results.';

/** Lines of an entry's Cypher shown in the list. */
const PREVIEW_LINES = 3;

const styles = {
	block: { display: 'flex', flexWrap: 'wrap', gap: 6, paddingBottom: 12 } as CSSProperties,
	row: { padding: '8px 0', borderBottom: '1px solid var(--rr-bg-widget)', display: 'flex', flexDirection: 'column', gap: 6 } as CSSProperties,
	cypher: { margin: 0, fontFamily: 'var(--rr-font-mono, monospace)', fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-word', color: 'var(--rr-text-secondary)' } as CSSProperties,
	actions: { display: 'flex', flexWrap: 'wrap', gap: 6 } as CSSProperties,
	meta: { fontSize: 11.5, lineHeight: 1.5, color: 'var(--rr-text-secondary)' } as CSSProperties,
};

/** Props for the {@link HistoryPanel} component. */
export interface HistoryPanelProps {
	/** The connection whose history is shown. */
	endpoint: GraphEndpoint;
	/** Whether the drawer is open. */
	open: boolean;
	/** Fired when the user dismisses the drawer. */
	onClose: () => void;
	/** Put an entry's Cypher into the editor. */
	onOpen: (cypher: string) => void;
}

/**
 * The history drawer for one connection.
 *
 * @param props - {@link HistoryPanelProps}.
 * @returns The drawer.
 */
export const HistoryPanel: React.FC<HistoryPanelProps> = ({ endpoint, open, onClose, onOpen }) => {
	const entries = useHistory(endpoint.key);
	const recording = useRecording(endpoint.key);
	const [clearing, setClearing] = useState(false);

	const toggleRecording = (): void => {
		setRecording(endpoint.key, !recording);
		announce(recording ? 'Recording is off for this connection' : 'Recording is on for this connection');
	};

	return (
		<>
			<DetailPanel open={open} onClose={onClose} modeless width={440} persistKey="graphHistoryWidth" title="History" subtitle={`${endpoint.nodeName} · this connection`}>
				<div style={styles.block}>
					<Button variant="ghost" small pressed={recording} title="Keep the queries you run on this connection" onClick={toggleRecording}>
						{recording ? 'Recording: on' : 'Recording: off'}
					</Button>
					<Button variant="ghost" small disabled={entries.length === 0} disabledReason="There is no history to clear" onClick={() => setClearing(true)}>
						Clear…
					</Button>
				</div>

				<Section label={`Runs (${entries.length})`}>
					{entries.length === 0 && (recording ? <EmptyState title="No history yet" description="Queries you run on this connection appear here." /> : <EmptyState title="Recording is off for this connection" description="Turn recording on to keep the queries you run." />)}
					{entries.map((entry) => {
						const cut = historyCutText(entry);
						const when = new Date(entry.at).toLocaleString();
						return (
							<div key={entry.id} style={styles.row}>
								<span style={styles.meta}>
									{when} · {entrySummary(entry)}
								</span>
								<pre style={styles.cypher}>{entry.cypher.trim().split('\n').slice(0, PREVIEW_LINES).join('\n')}</pre>
								{cut && <span style={styles.meta}>{cut}</span>}
								<div style={styles.actions}>
									<Button variant="secondary" small disabled={cut !== null} disabledReason={cut ?? undefined} ariaLabel={`Open the query run at ${when} in the editor`} onClick={() => onOpen(entry.cypher)}>
										Open in editor
									</Button>
									<Button
										variant="ghost"
										small
										ariaLabel={`Delete the query run at ${when}`}
										onClick={() => {
											removeEntry(endpoint.key, entry.id);
											announce('History entry deleted');
										}}
									>
										Delete
									</Button>
								</div>
							</div>
						);
					})}
				</Section>

				<div style={styles.meta}>{PRIVACY_NOTICE}</div>
			</DetailPanel>

			{clearing && (
				<ConfirmDialog
					title="Clear history?"
					message={`Clear ${entries.length} ${entries.length === 1 ? 'entry' : 'entries'} for ${endpoint.nodeName}? This cannot be undone.`}
					confirmLabel="Clear"
					destructive
					onCancel={() => setClearing(false)}
					onConfirm={() => {
						clearForKey(endpoint.key);
						setClearing(false);
						announce('History cleared');
					}}
				/>
			)}
		</>
	);
};

export default HistoryPanel;
