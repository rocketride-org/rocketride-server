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
// QUERY VIEW — one read_query run surface for one graph node
// =============================================================================
//
// On mount the node is probed for Cypher (connect/session.ts). A Cypher node
// gets the Cypher editor, a Run button and the raw rows as a plain table; a
// node without Cypher gets a notice and nothing to run. read_query reports a
// refusal or a Cypher error as a value (`valid: false`), shown as an error
// banner; when the error names a position, the editor marks it and puts the
// caret there. Only a transport failure throws. Saved and Styles open the
// per-connection drawers kept in workspace prefs; opening a saved query over
// text that has not been run asks first.
// =============================================================================

import React, { useEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Banner, Button, ConfirmDialog, EmptyState } from 'shell';
import { announce } from 'shared/explorer';
import { createLatestGate } from 'shared/utils/latestGate';
import { CypherEditor } from '../components/CypherEditor';
import type { CypherMark } from '../components/CypherEditor';
import { SavedQueriesPanel } from '../components/SavedQueriesPanel';
import { StylesPanel } from '../components/StylesPanel';
import { probeGraphEndpoint } from '../connect';
import type { GraphEndpoint, GraphProbe, ReadQueryResult } from '../connect';
import { failureMark, locateFailure } from '../graph/errorPosition';
import { useGraphEnv } from '../graphEnv';
import { GraphIcon } from '../icons';

const styles = {
	root: { display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0, minWidth: 0, padding: 16, gap: 12 } as CSSProperties,
	center: { display: 'flex', flex: 1, alignItems: 'center', justifyContent: 'center' } as CSSProperties,
	header: { fontSize: 13, color: 'var(--rr-text-secondary)' } as CSSProperties,
	actions: { display: 'flex', alignItems: 'center', gap: 8 } as CSSProperties,
	count: { fontSize: 12, color: 'var(--rr-text-secondary)' } as CSSProperties,
	tableWrap: { flex: 1, minHeight: 0, overflow: 'auto', border: '1px solid var(--rr-border)', borderRadius: 4 } as CSSProperties,
	table: { borderCollapse: 'collapse', fontFamily: 'var(--rr-font-mono)', fontSize: 12, width: '100%' } as CSSProperties,
	cell: { padding: '4px 8px', borderBottom: '1px solid var(--rr-border)', textAlign: 'left', verticalAlign: 'top', whiteSpace: 'pre', color: 'var(--rr-text-primary)' } as CSSProperties,
};

/** The query a new frame starts with. */
const DEFAULT_QUERY = 'MATCH (n) RETURN n LIMIT 25';

/** What a frame shows instead of the run surface, from the probe. */
export interface ProbeNotice {
	title: string;
	description: string;
}

/**
 * The notice for a probe outcome.
 *
 * @param probe - What the probe learned.
 * @param nodeName - The node's display name.
 * @returns The notice, or null when the node runs Cypher.
 */
export function probeNotice(probe: GraphProbe, nodeName: string): ProbeNotice | null {
	if (probe.kind === 'cypher') return null;
	if (probe.kind === 'error') return { title: 'Could not reach the node', description: probe.message };
	return { title: nodeName, description: 'This node does not speak Cypher, so Graph Explorer cannot query it.' };
}

/**
 * The text of one result cell: strings as they are, anything else as JSON
 * (node and relationship cells are references into the reply's lists).
 *
 * @param value - The cell.
 * @returns Its text.
 */
function cellText(value: unknown): string {
	if (typeof value === 'string') return value;
	if (value === undefined) return '';
	return JSON.stringify(value);
}

/**
 * The column names of the rows, in first-seen order.
 *
 * @param rows - The result rows.
 * @returns The columns.
 */
function columnsOf(rows: ReadQueryResult['rows']): string[] {
	const seen = new Set<string>();
	for (const row of rows) for (const key of Object.keys(row)) seen.add(key);
	return [...seen];
}

/**
 * The sentence for a cut result.
 *
 * @param result - The reply.
 * @returns The sentence, or null when nothing was cut.
 */
function truncatedText(result: ReadQueryResult): string | null {
	if (!result.truncated) return null;
	if (result.truncated_by === 'rows' && result.row_limit !== undefined) return `Only the first ${result.row_limit} rows are shown.`;
	return `The result was cut at the node's ${result.truncated_by ?? 'size'} cap.`;
}

/**
 * Whether loading a query would throw away text typed since the last run or
 * load.
 *
 * @param editor - The editor's text now.
 * @param committed - The text last run or loaded.
 * @returns True when the editor holds unrun text.
 */
export function replacesUnrunText(editor: string, committed: string): boolean {
	return editor.trim().length > 0 && editor !== committed;
}

/**
 * The run surface of one graph endpoint.
 *
 * @param props.endpoint - The node to query.
 */
const QueryView: React.FC<{ endpoint: GraphEndpoint }> = ({ endpoint }) => {
	const env = useGraphEnv();
	const session = useMemo(() => (env.ready ? env.getSession(endpoint) : null), [env, endpoint]);
	const [probe, setProbe] = useState<GraphProbe | null>(null);
	const [query, setQuery] = useState(DEFAULT_QUERY);
	// The editor text now, so a failure is marked only in the text it was found in.
	const queryRef = useRef(DEFAULT_QUERY);
	const [mark, setMark] = useState<CypherMark | null>(null);
	const [running, setRunning] = useState(false);
	const [result, setResult] = useState<ReadQueryResult | null>(null);
	const [runError, setRunError] = useState<string | null>(null);
	const [drawer, setDrawer] = useState<'saved' | 'styles' | null>(null);
	const [pendingLoad, setPendingLoad] = useState<string | null>(null);
	// The text last run or loaded: anything else in the editor is the user's draft.
	const committed = useRef(DEFAULT_QUERY);
	// Only the newest run writes its answer: an older one that lands last is dropped.
	const gate = useRef(createLatestGate());

	useEffect(() => {
		if (!session) return undefined;
		let alive = true;
		setProbe(null);
		void probeGraphEndpoint(session).then((outcome) => { if (alive) setProbe(outcome); });
		return () => { alive = false; };
	}, [session]);

	const edit = (text: string): void => {
		queryRef.current = text;
		setQuery(text);
		setMark(null);
	};

	const run = (): void => {
		// The ref, not the state: Ctrl/Cmd+Enter can come before the render of the last keystroke.
		const sent = queryRef.current;
		if (!session || probe?.kind !== 'cypher' || !sent.trim()) return;
		const { dialect } = probe;
		const ticket = gate.current.take();
		committed.current = sent;
		setRunning(true);
		setRunError(null);
		setMark(null);
		session.readQuery(sent)
			.then((reply) => {
				if (!gate.current.isLatest(ticket)) return;
				setResult(reply);
				if (reply.valid) {
					announce(`${reply.rows.length} rows`);
					return;
				}
				const error = reply.error ?? '';
				const at = locateFailure(sent, error, dialect);
				const next = failureMark(at, sent, queryRef.current, error);
				if (next) setMark(next);
				announce(at ? `The query failed at line ${at.line}, column ${at.column}` : 'The query was refused');
			})
			.catch((err: unknown) => {
				if (gate.current.isLatest(ticket)) setRunError(err instanceof Error ? err.message : String(err));
			})
			.finally(() => {
				if (gate.current.isLatest(ticket)) setRunning(false);
			});
	};

	/** Put a query into the editor. */
	const load = (next: string): void => {
		committed.current = next;
		queryRef.current = next;
		setQuery(next);
		setMark(null);
		announce('Loaded the query into the editor');
	};

	/** Open a saved query, asking first when it would replace unrun text. */
	const openSaved = (next: string): void => {
		if (replacesUnrunText(queryRef.current, committed.current)) setPendingLoad(next);
		else load(next);
	};

	if (!session) return <div style={styles.center}><EmptyState icon={<GraphIcon />} title="Not connected" description="Connect to a RocketRide server to query this node." /></div>;
	if (!probe) return <div style={styles.center}><EmptyState icon={<GraphIcon />} title={endpoint.nodeName} description="Checking the node…" /></div>;
	if (probe.kind !== 'cypher') {
		const notice = probeNotice(probe, endpoint.nodeName)!;
		return <div style={styles.center}><EmptyState icon={<GraphIcon />} title={notice.title} description={notice.description} /></div>;
	}

	const columns = result?.valid ? columnsOf(result.rows) : [];
	const cut = result?.valid ? truncatedText(result) : null;
	return (
		<div style={styles.root}>
			<div style={styles.header}>{endpoint.nodeName} · {endpoint.pipelineName} · {probe.dialect}</div>
			<CypherEditor value={query} onChange={edit} onRun={run} mark={mark} />
			<div style={styles.actions}>
				<Button variant="primary" onClick={run} disabled={running || !query.trim()}>{running ? 'Running…' : 'Run'}</Button>
				<Button variant="ghost" pressed={drawer === 'saved'} ariaExpanded={drawer === 'saved'} title="Save the editor's query, or open one saved on this connection" onClick={() => setDrawer(drawer === 'saved' ? null : 'saved')}>
					Saved
				</Button>
				<Button variant="ghost" pressed={drawer === 'styles'} ariaExpanded={drawer === 'styles'} title="Choose a colour, size and caption per label" onClick={() => setDrawer(drawer === 'styles' ? null : 'styles')}>
					Styles
				</Button>
				{result?.valid && <span style={styles.count}>{result.rows.length} rows</span>}
			</div>
			{runError && <Banner variant="error">{runError}</Banner>}
			{result && !result.valid && <Banner variant="error">{result.error ?? 'The node refused the query.'}</Banner>}
			{cut && <Banner variant="warning">{cut}</Banner>}
			{result?.valid && (
				<div style={styles.tableWrap}>
					<table style={styles.table}>
						<thead>
							<tr>{columns.map((col) => <th key={col} style={styles.cell}>{col}</th>)}</tr>
						</thead>
						<tbody>
							{result.rows.map((row, i) => (
								<tr key={i}>{columns.map((col) => <td key={col} style={styles.cell}>{cellText(row[col])}</td>)}</tr>
							))}
						</tbody>
					</table>
				</div>
			)}
			<SavedQueriesPanel endpoint={endpoint} open={drawer === 'saved'} onClose={() => setDrawer(null)} editorCypher={query} onOpen={openSaved} />
			<StylesPanel session={session} open={drawer === 'styles'} onClose={() => setDrawer(null)} />
			{pendingLoad !== null && (
				<ConfirmDialog
					title="Replace editor text?"
					message="The editor holds text that has not been run. Loading this query replaces it."
					confirmLabel="Replace"
					onConfirm={() => {
						load(pendingLoad);
						setPendingLoad(null);
					}}
					onCancel={() => setPendingLoad(null)}
				/>
			)}
		</div>
	);
};

export default QueryView;
