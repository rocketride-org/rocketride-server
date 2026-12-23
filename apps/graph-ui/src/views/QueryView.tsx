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
// gets the Cypher editor, a Run button and the rows, shown in the result grid
// with each node, relationship and path cell resolved (graph/results.ts), or
// on the graph canvas (components/GraphView.tsx); a grid row opens in the
// shared RowInspector. A node without Cypher gets a notice and nothing to run.
// Runs go through the shared statement runner (graph/runConfig.ts): a second
// Run replaces the one in flight (read_query cannot write), Stop waiting drops
// a late answer, and an older answer never replaces a newer one. A refusal or Cypher error shows the
// node's sentence; when it names a position, the editor marks it and puts the
// caret there. The editor's completion comes from `get_schema`, asked once
// the probe finds Cypher; when it cannot be read, completion offers clauses
// only. Saved and Styles open the per-connection drawers kept in workspace
// prefs; opening a saved query over text that has not been run asks first.
// Every finished run is recorded through the runner's `record` hook
// (recordedRunHooks) into History (userData/history.ts), which opens a past
// run the same way. Ask sends a question to `get_query` and loads the Cypher
// it returns the same way (askForDraft), under a banner, without running it:
// only Run sends it, as read_query. When it would replace unrun text, the
// prompt shows the Cypher, so it is seen even if the user keeps their text.
// Overview counts what the node's `get_schema` lists. Write sends the
// editor's text to the node's `execute` tool, always after a confirmation;
// after a refusal its button is disabled with the node's sentence.
// A connection holds up to eight query tabs (graph/queryTabs.ts) on the shell
// TabControl. Each tab (QueryPane) keeps its own text, run and result while
// another is shown, and mounts nothing until it is shown again; a tab holding
// unrun text asks before it closes, and a closed tab's run waiting for its
// answer is dropped into History. The probe, the write runner and the drawers
// belong to the connection; showing another tab closes the open drawer.
// =============================================================================

import React, { useEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Banner, Button, ConfirmDialog, EmptyState, TabControl, commonStyles, useLatest } from 'shell';
import type { ViewMenu } from 'shell';
import { RowInspector, SavedQueriesPanel, announce, useStatementRunner } from 'shared/explorer';
import { AskBar } from '../components/AskBar';
import { CypherEditor } from '../components/CypherEditor';
import type { CypherMark } from '../components/CypherEditor';
import { GraphView } from '../components/GraphView';
import { HistoryPanel } from '../components/HistoryPanel';
import { OverviewPanel } from '../components/OverviewPanel';
import { ResultTable } from '../components/ResultTable';
import { StylesPanel } from '../components/StylesPanel';
import { WriteConsole, useWriteRunner } from '../components/WriteConsole';
import type { WriteRunner } from '../components/WriteConsole';
import { probeGraphEndpoint } from '../connect';
import type { CypherDialect, GraphEndpoint, GraphProbe, GraphSession } from '../connect';
import type { ICompletionModel } from '../cypher/completion';
import { ASK_DRAFT_HEADLINE, askDraftText } from '../graph/ask';
import { failureMark, locateFailure } from '../graph/errorPosition';
import { INITIAL_QUERY_TABS, MAX_QUERY_TABS, addQueryTab, closeQueryTab } from '../graph/queryTabs';
import type { QueryTab } from '../graph/queryTabs';
import { countText, resolveResult, truncationText } from '../graph/results';
import { inspectRow } from '../graph/rowInspect';
import { parseSchema } from '../graph/schemaView';
import type { SchemaView } from '../graph/schemaView';
import { useGraphEnv } from '../graphEnv';
import { GraphIcon } from '../icons';
import { emitRun, recordedRunHooks } from '../userData/history';
import { SAVED_PRIVACY_NOTICE, savedQueries } from '../userData/savedQueries';

const styles = {
	frame: { ...commonStyles.columnFill, minWidth: 0 } as CSSProperties,
	root: { display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0, minWidth: 0, padding: 16, gap: 12 } as CSSProperties,
	center: { display: 'flex', flex: 1, alignItems: 'center', justifyContent: 'center' } as CSSProperties,
	header: { fontSize: 13, color: 'var(--rr-text-secondary)' } as CSSProperties,
	actions: { display: 'flex', alignItems: 'center', gap: 8 } as CSSProperties,
	count: { fontSize: 12, color: 'var(--rr-text-secondary)' } as CSSProperties,
	results: { display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 } as CSSProperties,
	verbatim: { margin: '4px 0 0', whiteSpace: 'pre-wrap', fontFamily: 'var(--rr-font-mono)', fontSize: 12 } as CSSProperties,
};

/** The query a new frame starts with. */
const DEFAULT_QUERY = 'MATCH (n) RETURN n LIMIT 25';

/** Shown, and announced on a refused add, once a connection holds MAX_QUERY_TABS. */
const TAB_CAP_TEXT = `At most ${MAX_QUERY_TABS} query tabs. Close one to open another.`;

/** The connection's open drawer. */
type Drawer = 'saved' | 'styles' | 'history' | 'overview' | 'write' | null;

/** What QueryView asks of a mounted tab. */
interface PaneHandle {
	/** Whether its editor holds unrun text. */
	unrun: () => boolean;
	/** Drops its run waiting for an answer, recording it in History. */
	drop: () => void;
}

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

/** Props of one query tab's run surface. */
interface QueryPaneProps {
	endpoint: GraphEndpoint;
	/** Null until connected; the pane renders only with a session and a dialect. */
	session: GraphSession | null;
	dialect: CypherDialect | null;
	completion: ICompletionModel | null;
	writes: WriteRunner;
	drawer: Drawer;
	setDrawer: (next: Drawer) => void;
	tab: QueryTab;
	/** Whether this tab is shown; a hidden tab keeps its state and renders nothing. */
	active: boolean;
	/** Per tab id, the tab's handle; used on a close. */
	panes: React.MutableRefObject<Record<string, PaneHandle>>;
}

/** The run surface of one query tab. */
const QueryPane: React.FC<QueryPaneProps> = ({ endpoint, session, dialect, completion, writes, drawer, setDrawer, tab: queryTab, active, panes }) => {
	const [query, setQuery] = useState(DEFAULT_QUERY);
	// The editor text now, so a failure is marked only in the text it was found in.
	const queryRef = useRef(DEFAULT_QUERY);
	const [mark, setMark] = useState<CypherMark | null>(null);
	// A load waiting on the replace prompt, with the question when it came from Ask.
	const [pendingLoad, setPendingLoad] = useState<{ cypher: string; asked: string | null } | null>(null);
	// The question whose Cypher the editor holds, unedited and not yet run.
	const [draft, setDraft] = useState<string | null>(null);
	const [tab, setTab] = useState<'table' | 'graph'>('table');
	// The grid row open in the inspector.
	const [inspected, setInspected] = useState<number | null>(null);
	// The text last run or loaded: anything else in the editor is the user's draft.
	const committed = useRef(DEFAULT_QUERY);
	// The text of the last run sent, so a repeat of the query in flight (a held Ctrl/Cmd+Enter, a double click) is not sent again.
	const sentRef = useRef<string | null>(null);

	// What a hidden tab announces starts with the tab's name. A ref: the runner keeps the hooks of the render that started the run.
	const shownRef = useLatest(active);
	const say = (text: string): void => announce(shownRef.current ? text : `${queryTab.label}: ${text}`);

	const runner = useStatementRunner({
		...recordedRunHooks(session, endpoint.key, emitRun),
		canRun: () => session !== null && dialect !== null,
		// read_query cannot write, so a newer run may replace the one in flight.
		supersede: true,
		onStart: () => {
			setMark(null);
			setInspected(null);
		},
		onFailure: (notice, failed) => {
			if (notice.kind !== 'invalid' || !dialect) {
				// A shown tab's error banner announces this; a hidden tab renders none.
				if (!shownRef.current) say(notice.headline);
				return;
			}
			const at = locateFailure(failed.cypher, notice.verbatim, dialect);
			const next = failureMark(at, failed.cypher, queryRef.current, notice.verbatim);
			if (next) setMark(next);
			say(at ? `The query failed at line ${at.line}, column ${at.column}` : 'The query was refused');
		},
		onFinished: (end) => {
			if (end.shown) say(countText(end.shown.rowCount ?? 0, 'row'));
		},
	});
	// A new session (a reconnect, an edited connection) drops the old one's call, so its answer is never shown.
	const { dropRun } = runner;
	useEffect(() => () => dropRun('The connection changed, so the answer to the last run was dropped. The query may still be running on the node.'), [session, dropRun]);
	const shown = runner.selectedRun !== null ? runner.runs[runner.selectedRun] ?? null : null;
	const resolved = useMemo(() => (shown?.reply ? resolveResult(shown.reply) : null), [shown]);
	const row = useMemo(() => (resolved && inspected !== null ? inspectRow(resolved, inspected) : null), [resolved, inspected]);
	useEffect(() => {
		const handles = panes.current;
		handles[queryTab.id] = {
			unrun: () => replacesUnrunText(queryRef.current, committed.current),
			drop: () => dropRun('The tab was closed, so the answer to its last run was dropped.'),
		};
		return () => { delete handles[queryTab.id]; };
	}, [panes, queryTab.id, dropRun]);
	// A hidden tab closes its inspector, which would otherwise take focus from the tab strip when the tab is shown again.
	useEffect(() => {
		if (!active) setInspected(null);
	}, [active]);

	const edit = (text: string): void => {
		queryRef.current = text;
		setQuery(text);
		setMark(null);
		setDraft(null);
	};

	const run = (): void => {
		// The ref, not the state: Ctrl/Cmd+Enter can come before the render of the last keystroke.
		const sent = queryRef.current;
		if (!sent.trim() || (runner.running && sent === sentRef.current)) return;
		sentRef.current = sent;
		committed.current = sent;
		setDraft(null);
		void runner.runTargets([{ text: sent }]);
	};

	/** Open a grid row in the inspector, closing any drawer. */
	const openRow = (index: number): void => {
		setDrawer(null);
		setInspected(index);
	};

	/** Put a query into the editor; `asked` is the question when it came from Ask. */
	const load = (next: string, asked: string | null = null): void => {
		committed.current = next;
		queryRef.current = next;
		setQuery(next);
		setMark(null);
		setDraft(asked);
		announce(asked === null ? 'Loaded the query into the editor' : 'The Cypher from Ask is in the editor. Nothing has run.');
	};

	/** Open a saved query, a past run or an Ask draft, asking first when it would replace unrun text. Nothing runs. */
	const openSaved = (next: string, asked: string | null = null): void => {
		if (replacesUnrunText(queryRef.current, committed.current)) setPendingLoad({ cypher: next, asked });
		else load(next, asked);
	};

	if (!active || !session || !dialect) return null;

	const cut = resolved ? truncationText(resolved.truncation) : null;
	const failure = runner.failure?.notice ?? null;
	const menu: ViewMenu | null = resolved && {
		entries: [
			{ id: 'table', label: 'Table', count: resolved.rows.length },
			{ id: 'graph', label: 'Graph', count: resolved.entities.nodes.size },
		],
	};
	return (
		<div style={styles.root}>
			<div style={styles.header}>{endpoint.nodeName} · {endpoint.pipelineName} · {dialect}</div>
			<AskBar session={session} onDraft={openSaved} />
			{draft !== null && <Banner variant="info">{ASK_DRAFT_HEADLINE} {askDraftText(draft)}</Banner>}
			<CypherEditor value={query} onChange={edit} onRun={run} mark={mark} completion={completion} />
			<div style={styles.actions}>
				<Button variant="primary" onClick={run} disabled={!query.trim() || (runner.running && query === sentRef.current)} title={runner.running ? 'Send the editor\'s query in place of the running one, whose answer will not be shown' : undefined}>
					{!runner.running ? 'Run' : query === sentRef.current ? 'Running…' : 'Run edited query'}
				</Button>
				{runner.inFlight && (
					<Button variant="ghost" title="Stop waiting for the answer. This does not cancel the query on the node." onClick={runner.stopWaiting}>
						Stop waiting
					</Button>
				)}
				<Button variant="ghost" pressed={drawer === 'saved'} ariaExpanded={drawer === 'saved'} title="Save the editor's query, or open one saved on this connection" onClick={() => setDrawer(drawer === 'saved' ? null : 'saved')}>
					Saved
				</Button>
				<Button variant="ghost" pressed={drawer === 'styles'} ariaExpanded={drawer === 'styles'} title="Choose a colour, size and caption per label" onClick={() => setDrawer(drawer === 'styles' ? null : 'styles')}>
					Styles
				</Button>
				<Button variant="ghost" pressed={drawer === 'history'} ariaExpanded={drawer === 'history'} title="Open a query run earlier on this connection" onClick={() => setDrawer(drawer === 'history' ? null : 'history')}>
					History
				</Button>
				<Button variant="ghost" pressed={drawer === 'overview'} ariaExpanded={drawer === 'overview'} title="Labels, relationship types and property keys of this node" onClick={() => setDrawer(drawer === 'overview' ? null : 'overview')}>
					Overview
				</Button>
				<Button variant="ghost" pressed={drawer === 'write'} ariaExpanded={drawer === 'write'} title="Send the editor's statement to the node's execute tool, after a confirmation" onClick={() => setDrawer(drawer === 'write' ? null : 'write')}>
					Write
				</Button>
				{resolved && <span style={styles.count}>{countText(resolved.rows.length, 'row')} · {countText(resolved.entities.nodes.size, 'node')} · {countText(resolved.entities.relationships.size, 'relationship')}</span>}
			</div>
			{failure && (
				<Banner variant="error">
					{failure.headline}
					{failure.verbatim !== failure.headline && <pre style={styles.verbatim}>{failure.verbatim}</pre>}
				</Banner>
			)}
			{runner.abandonNotice && <Banner variant="warning">{runner.abandonNotice}</Banner>}
			{cut && <Banner variant="warning">{cut}</Banner>}
			{menu && (
				<TabControl
					menu={menu}
					activeId={tab}
					onSelect={(id) => {
						setInspected(null);
						setTab(id === 'graph' ? 'graph' : 'table');
					}}
				/>
			)}
			{resolved && tab === 'graph' && <GraphView entities={resolved.entities} endpointKey={endpoint.key} />}
			{resolved && tab === 'table' && <div style={styles.results}><ResultTable result={resolved} onRowOpen={openRow} /></div>}
			<RowInspector open={row !== null} title={row?.title ?? ''} fields={row?.fields ?? []} json={row?.json ?? ''} note={row?.note ?? ''} onClose={() => setInspected(null)} />
			<SavedQueriesPanel store={savedQueries} endpoint={endpoint} open={drawer === 'saved'} onClose={() => setDrawer(null)} editorText={query} onOpen={openSaved} persistKey="graphSavedWidth" privacyNotice={SAVED_PRIVACY_NOTICE} />
			<HistoryPanel endpoint={endpoint} open={drawer === 'history'} onClose={() => setDrawer(null)} onOpen={openSaved} />
			<StylesPanel session={session} open={drawer === 'styles'} onClose={() => setDrawer(null)} />
			<OverviewPanel session={session} dialect={dialect} open={drawer === 'overview'} onClose={() => setDrawer(null)} />
			<WriteConsole runner={writes} endpoint={endpoint} dialect={dialect} open={drawer === 'write'} onClose={() => setDrawer(null)} editorText={query} />
			{pendingLoad !== null && (
				<ConfirmDialog
					title="Replace editor text?"
					message={pendingLoad.asked === null ? 'The editor holds text that has not been run. Loading this query replaces it.' : (
						// Ask's Cypher is shown here too, so cancelling does not drop it unseen.
						<>
							The editor holds text that has not been run. Loading the Cypher Ask wrote replaces it. Nothing runs either way.
							<pre style={{ ...styles.verbatim, maxHeight: 240, overflow: 'auto' }}>{pendingLoad.cypher}</pre>
						</>
					)}
					confirmLabel="Replace"
					onConfirm={() => {
						load(pendingLoad.cypher, pendingLoad.asked);
						setPendingLoad(null);
					}}
					onCancel={() => setPendingLoad(null)}
				/>
			)}
		</div>
	);
};

/**
 * The query tabs of one graph endpoint.
 *
 * @param props.endpoint - The node to query.
 */
const QueryView: React.FC<{ endpoint: GraphEndpoint }> = ({ endpoint }) => {
	const env = useGraphEnv();
	const session = useMemo(() => (env.ready ? env.getSession(endpoint) : null), [env, endpoint]);
	const [probe, setProbe] = useState<GraphProbe | null>(null);
	const [schema, setSchema] = useState<SchemaView | null>(null);
	const [drawer, setDrawer] = useState<Drawer>(null);
	const [tabs, setTabs] = useState(INITIAL_QUERY_TABS);
	const panes = useRef<Record<string, PaneHandle>>({});
	// A tab whose close waits on the discard prompt.
	const [closing, setClosing] = useState<QueryTab | null>(null);
	// Showing another tab closes the drawer, before it renders: one opening with the tab would take focus from the tab strip and ask the node again.
	const [drawerTab, setDrawerTab] = useState(tabs.activeId);
	if (drawerTab !== tabs.activeId) {
		setDrawerTab(tabs.activeId);
		setDrawer(null);
	}

	useEffect(() => {
		if (!session) return undefined;
		let alive = true;
		setProbe(null);
		void probeGraphEndpoint(session).then((outcome) => { if (alive) setProbe(outcome); });
		return () => { alive = false; };
	}, [session]);

	const dialect = probe?.kind === 'cypher' ? probe.dialect : null;
	useEffect(() => {
		setSchema(null);
		if (!session || !dialect) return undefined;
		let alive = true;
		session.getSchema()
			.then((answer) => { if (alive) setSchema(parseSchema(answer)); })
			.catch(() => undefined);
		return () => { alive = false; };
	}, [session, dialect]);
	const completion = useMemo<ICompletionModel | null>(() => (dialect ? { schema, dialect } : null), [schema, dialect]);

	// A write's answer or failure lives in the Write drawer, so it opens when the write settles.
	const writes = useWriteRunner(session, endpoint.key, dialect, () => setDrawer('write'));

	const atCap = tabs.tabs.length >= MAX_QUERY_TABS;
	const add = (): void => {
		if (atCap) announce(TAB_CAP_TEXT);
		else setTabs(addQueryTab);
	};
	const remove = (id: string): void => {
		panes.current[id]?.drop();
		setTabs((state) => closeQueryTab(state, id));
	};
	const close = (id: string): void => {
		const tab = tabs.tabs.find((t) => t.id === id);
		if (tab && panes.current[id]?.unrun()) setClosing(tab);
		else remove(id);
	};

	const notice = !session
		? { title: 'Not connected', description: 'Connect to a RocketRide server to query this node.' }
		: !probe
			? { title: endpoint.nodeName, description: 'Checking the node…' }
			: probeNotice(probe, endpoint.nodeName);
	// The tabs stay mounted behind the notice, so a reconnect keeps their text and runs.
	return (
		<div style={styles.frame}>
			{notice ? (
				<div style={styles.center}><EmptyState icon={<GraphIcon />} title={notice.title} description={notice.description} /></div>
			) : (
				<TabControl
					menu={{ entries: tabs.tabs }}
					activeId={tabs.activeId}
					onSelect={(id: string) => setTabs((state) => ({ ...state, activeId: id }))}
					onClose={tabs.tabs.length > 1 ? close : undefined}
					onAdd={add}
					addLabel="New query tab"
					trailing={atCap ? <span style={styles.count}>{TAB_CAP_TEXT}</span> : undefined}
				/>
			)}
			{tabs.tabs.map((tab) => (
				<QueryPane key={tab.id} endpoint={endpoint} session={session} dialect={dialect} completion={completion} writes={writes} drawer={drawer} setDrawer={setDrawer} tab={tab} active={!notice && tab.id === tabs.activeId} panes={panes} />
			))}
			{closing !== null && (
				<ConfirmDialog
					title={`Close ${closing.label}?`}
					message="This tab holds text that has not been run. Closing the tab discards it."
					confirmLabel="Close tab"
					onConfirm={() => {
						remove(closing.id);
						setClosing(null);
					}}
					onCancel={() => setClosing(null)}
				/>
			)}
		</div>
	);
};

export default QueryView;
