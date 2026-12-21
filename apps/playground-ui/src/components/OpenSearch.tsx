// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * OpenSearch — the top of the sidebar: a search field, "Open an agent…"
 * (Simple) or "Open a pipeline…" (Advanced), and the lists it opens from
 * (mockup r4, W3 and W5). Advanced lists your running Play runs first; both
 * list your organization's agents, narrowed as you type; once you type, the
 * store's matches follow, and a typed address is a row of its own.
 *
 * The lists show in the tree's place (the children) while the field holds
 * the focus or a term, and always when `alwaysOpen`. ↑ ↓ move the highlight,
 * Enter opens it, Esc clears the search and gives the tree back. The rows
 * follow the tree's anatomy (panelStyles); the shell has no tree control.
 */

import React, { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { InputField, commonStyles, useShellConnection } from 'shell';
import { fetchOwnPipes, searchStorePipes } from 'shared/components/pipe-picker';
import type { IPipeEntry, PipeCatalogCall } from 'shared/components/pipe-picker';
import { PANEL_HOVER_BG, panelStyles } from 'shared/tools/core/chrome/panelStyles';
import { AgentTile } from './AgentTile';
import { addressRow, allRows, highlightAt, moveHighlight, pipeRows, runningRows, storeRows } from '../core/openList';
import type { HighlightPick, OpenRow, OpenSection, StoreAnswer, TaskLike } from '../core/openList';
import { describeError } from 'shared/explorer/errors';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	field: {
		padding: '8px 8px 6px',
		flexShrink: 0,
	} as CSSProperties,
	input: {
		width: '100%',
		boxSizing: 'border-box',
	} as CSSProperties,
	// The lists scroll as the tree does, below the field.
	lists: {
		flex: 1,
		minHeight: 0,
		overflowY: 'auto',
	} as CSSProperties,
	// One section's rows, at the tree's list padding.
	rows: {
		padding: '2px 6px',
	} as CSSProperties,
	row: {
		...panelStyles.row,
		gap: 8,
		padding: '4px 8px',
		lineHeight: '18px',
	} as CSSProperties,
	rowText: {
		flex: 1,
		minWidth: 0,
	} as CSSProperties,
	rowName: {
		...commonStyles.textEllipsis,
		fontWeight: 600,
	} as CSSProperties,
	rowNameMono: {
		...commonStyles.textEllipsis,
		fontWeight: 600,
		fontFamily: 'var(--rr-font-mono, monospace)',
		fontSize: 12,
	} as CSSProperties,
	rowLine: {
		...commonStyles.textEllipsis,
		fontSize: 11,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
	highlighted: {
		background: PANEL_HOVER_BG,
	} as CSSProperties,
};

// =============================================================================
// CONSTANTS
// =============================================================================

/** How long typing settles before the store is searched. */
const STORE_DEBOUNCE_MS = 250;

// =============================================================================
// TYPES
// =============================================================================

/** Props for {@link OpenSearch}. */
export interface IOpenSearchProps {
	/** Simple view: says "agent", and lists no Play runs. */
	simple: boolean;
	/** Show the lists even while the field is idle (the dev tool with no connections yet). */
	alwaysOpen: boolean;
	/** Opens a row: the address it names, and its name. */
	onOpen: (address: string, name: string) => void;
	/** What shows while the lists do not (the connections tree). */
	children: ReactNode;
}

/** One async list's state. */
interface Loaded<T> {
	value: T;
	loading: boolean;
	error: string | null;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders the search field and, while it is active, the lists in place of the children.
 *
 * @param props - {@link IOpenSearchProps}.
 * @returns The sidebar's top and body.
 */
export const OpenSearch: React.FC<IOpenSearchProps> = ({ simple, alwaysOpen, onOpen, children }) => {
	const { client, isConnected } = useShellConnection();
	const [term, setTerm] = useState('');
	const [focused, setFocused] = useState(false);
	// The row the user put the highlight on, by key, so a list that changes under it keeps it.
	const [picked, setPicked] = useState<HighlightPick | null>(null);
	const [own, setOwn] = useState<Loaded<IPipeEntry[]>>({ value: [], loading: true, error: null });
	const [store, setStore] = useState<Loaded<StoreAnswer>>({ value: { term: '', entries: [] }, loading: false, error: null });
	const [tasks, setTasks] = useState<TaskLike[]>([]);
	// The store search's ticket: an older search that answers late never replaces a newer one.
	const storeSeq = useRef(0);

	const active = focused || term.trim().length > 0 || alwaysOpen;
	const live = isConnected ? client : null;

	const call = useCallback<PipeCatalogCall>((args) => (live ? live.call<{ apps?: IPipeEntry[] }>('rrext_public_catalog', args) : Promise.reject(new Error('Not connected to a server.'))), [live]);

	// ── Reads ─────────────────────────────────────────────────────────────
	// Your organization's agents: once per connection.
	useEffect(() => {
		if (!live) return;
		let alive = true;
		setOwn((cur) => ({ ...cur, loading: true, error: null }));
		fetchOwnPipes(call)
			.then((value) => alive && setOwn({ value, loading: false, error: null }))
			.catch((err: unknown) => alive && setOwn({ value: [], loading: false, error: describeError(err).message }));
		return () => {
			alive = false;
		};
	}, [live, call]);

	// Your running Play runs (Advanced): read again each time the lists open.
	useEffect(() => {
		if (!live || simple || !active) return;
		let alive = true;
		live
			.getTasks()
			.then((rows) => alive && setTasks(rows as TaskLike[]))
			.catch(() => alive && setTasks([]));
		return () => {
			alive = false;
		};
	}, [live, simple, active]);

	// The store: searched once typing settles; a blank term searches nothing.
	useEffect(() => {
		// step: this search's ticket; with no connection or a blank term there is nothing to search
		const seq = ++storeSeq.current;
		if (!live || !term.trim()) {
			setStore({ value: { term, entries: [] }, loading: false, error: null });
			return;
		}
		// step: a new term's search starts; the last answer keeps the term it answers, so
		// storeRows draws nothing of it under this one (Enter cannot open a match of the old term)
		setStore((cur) => ({ ...cur, loading: true, error: null }));
		// step: the search runs once typing settles; an older search that answers late is dropped by its ticket
		const timer = setTimeout(() => {
			searchStorePipes(call, term)
				.then(({ entries }) => seq === storeSeq.current && setStore({ value: { term, entries }, loading: false, error: null }))
				.catch((err: unknown) => seq === storeSeq.current && setStore({ value: { term, entries: [] }, loading: false, error: describeError(err).message }));
		}, STORE_DEBOUNCE_MS);
		return () => clearTimeout(timer);
	}, [live, call, term]);

	// ── The lists ─────────────────────────────────────────────────────────
	const sections = useMemo<OpenSection[]>(() => {
		// step: a typed address first, so Enter on an address opens exactly it
		const out: OpenSection[] = [];
		const typed = addressRow(term);
		if (typed) out.push({ label: 'By address', rows: [typed] });
		// step: your Play runs (Advanced only), shown only when there are any
		if (!simple) {
			const running = runningRows(tasks, term);
			if (running.length > 0) out.push({ label: 'Running now', rows: running });
		}
		// step: your organization's agents, narrowed by the term; the note says why there are none
		const mine = pipeRows(own.value, term, 'own');
		const ownLabel = simple ? 'Your agents' : 'Your pipelines';
		const ownNote = own.loading ? 'Loading…' : own.error ? own.error : mine.length === 0 ? (term.trim() ? 'None match.' : simple ? 'No agents are published to you yet.' : 'No pipelines are published to you yet.') : undefined;
		out.push({ label: ownLabel, rows: mine, ...(ownNote ? { note: ownNote } : {}) });
		if (term.trim()) {
			// step: the store's matches for this term only, without the agents listed above
			const listed = new Set(own.value.map((e) => e.pipe));
			const found = storeRows(store.value, term, listed);
			const storeNote = store.loading ? 'Searching the store…' : store.error ? store.error : found.length === 0 ? 'No matches in the store.' : undefined;
			out.push({ label: 'Store', rows: found, ...(storeNote ? { note: storeNote } : {}) });
		}
		return out;
	}, [own, store, tasks, term, simple]);
	const rows = useMemo(() => allRows(sections), [sections]);

	// The highlight stays on the row picked under this term wherever an answer that
	// arrives later moves it; a new term, or a picked row that left, starts on the first row.
	const highlight = useMemo(() => highlightAt(rows, term, picked), [rows, term, picked]);

	/**
	 * Takes an edit of the search field: the term changes and the pick is forgotten.
	 *
	 * @param e - The field's change event.
	 */
	const handleTermChange = useCallback((e: React.ChangeEvent<HTMLInputElement>) => {
		// step: the new term is what the lists answer
		setTerm(e.target.value);
		// step: a pick belongs to the term it was made under, and an edit ends that term for
		// good: typing on and coming back to the same text must start on the first row again,
		// never on a row picked before the edit (answers arriving later do not come through here,
		// so they still keep the pick)
		setPicked(null);
	}, []);

	// ── Moves ─────────────────────────────────────────────────────────────

	/**
	 * Opens a row and gives the tree back.
	 *
	 * @param row - The row to open.
	 */
	const openRow = useCallback(
		(row: OpenRow) => {
			// step: the search is done: its term and pick go
			setTerm('');
			setPicked(null);
			// step: the field gives up the focus (a clicked row kept it), so the tree comes back
			if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
			onOpen(row.address, row.name);
		},
		[onOpen]
	);

	/**
	 * The field's keys: the arrows move the highlight, Enter opens it, Esc clears the search.
	 *
	 * @param e - The key event.
	 */
	const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>): void => {
		if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
			// step: the arrow picks the next row (stopping at the ends); the pick keeps it
			// highlighted while answers that arrive later change the lists around it
			e.preventDefault();
			const next = rows[moveHighlight(highlight, e.key === 'ArrowDown' ? 1 : -1, rows.length)];
			if (next) setPicked({ term, key: next.key });
		} else if (e.key === 'Enter') {
			// step: Enter opens the highlighted row, when there is one
			const row = rows[highlight];
			if (!row) return;
			e.preventDefault();
			openRow(row);
		} else if (e.key === 'Escape') {
			// step: Esc clears the search and its pick, and gives the tree back
			e.preventDefault();
			setTerm('');
			setPicked(null);
			e.currentTarget.blur();
		}
	};

	// ── View ──────────────────────────────────────────────────────────────
	let index = -1;
	return (
		<>
			<div style={styles.field}>
				<InputField type="search" style={styles.input} value={term} placeholder={simple ? 'Open an agent…' : 'Open a pipeline…'} aria-label={simple ? 'Open an agent' : 'Open a pipeline'} spellCheck={false} onChange={handleTermChange} onFocus={() => setFocused(true)} onBlur={() => setFocused(false)} onKeyDown={handleKeyDown} />
			</div>
			{!active ? (
				children
			) : (
				<div style={styles.lists} role="listbox" aria-label={simple ? 'Agents to open' : 'Pipelines to open'}>
					{sections.map((section) => (
						<React.Fragment key={section.label}>
							<div style={panelStyles.sectionLabel}>{section.label}</div>
							<div style={styles.rows}>
								{section.note && <div style={panelStyles.emptyLine}>{section.note}</div>}
								{section.rows.map((row) => {
									index += 1;
									const at = index;
									return (
										<div
											key={row.key}
											role="option"
											aria-selected={at === highlight}
											title={row.address}
											style={{ ...styles.row, ...(at === highlight ? styles.highlighted : {}) }}
											onMouseEnter={() => setPicked({ term, key: row.key })}
											// Keep the field's focus through the click, so the lists stay until the row opens.
											onMouseDown={(e) => e.preventDefault()}
											onClick={() => openRow(row)}
										>
											<AgentTile name={row.name} size="s" />
											<div style={styles.rowText}>
												<div style={row.mono ? styles.rowNameMono : styles.rowName}>{row.name}</div>
												<div style={styles.rowLine}>{row.line}</div>
											</div>
										</div>
									);
								})}
							</div>
						</React.Fragment>
					))}
				</div>
			)}
		</>
	);
};
