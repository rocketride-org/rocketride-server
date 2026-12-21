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
// EXPLORER — SAVED QUERIES PANEL (save the editor's text, open, rename, delete)
// =============================================================================
//
// Every write is synchronous and user-initiated while the drawer is mounted,
// through the app's saved-queries store (fresh read, one edit, write, read
// back). The list is read when the drawer opens and after each edit; another
// realm's change shows on the next open.
// =============================================================================

import React, { useCallback, useEffect, useState } from 'react';
import type { CSSProperties } from 'react';
import { Button, ConfirmDialog, DetailPanel, EmptyState, InputField, Section, usePrefs } from 'shell';
import { announce } from './a11y/announce';
import { MAX_SAVED_NAME_CHARS } from './savedQueries';
import type { ISavedQueriesStore, SavedQuery, SavedQueryEdit } from './savedQueries';
import type { ExplorerEndpoint } from './types';

const styles = {
	field: { width: '100%' } as CSSProperties,
	block: { display: 'flex', flexDirection: 'column', gap: 6, paddingBottom: 12 } as CSSProperties,
	row: { padding: '8px 0', borderBottom: '1px solid var(--rr-bg-widget)', display: 'flex', flexDirection: 'column', gap: 6 } as CSSProperties,
	text: { fontFamily: 'var(--rr-font-mono, monospace)', fontSize: 12, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', color: 'var(--rr-text-secondary)' } as CSSProperties,
	actions: { display: 'flex', flexWrap: 'wrap', gap: 6 } as CSSProperties,
	meta: { fontSize: 11.5, lineHeight: 1.5, color: 'var(--rr-text-secondary)' } as CSSProperties,
};

/** Props for the {@link SavedQueriesPanel} component. */
export interface SavedQueriesPanelProps<F extends string> {
	/** The app's saved-queries store. */
	store: ISavedQueriesStore<F>;
	/** The connection whose saved queries are shown. */
	endpoint: Pick<ExplorerEndpoint, 'key' | 'nodeName'>;
	/** Whether the drawer is open. */
	open: boolean;
	/** Fired when the user dismisses the drawer. */
	onClose: () => void;
	/** The editor's text, saved by Save. */
	editorText: string;
	/** Put a saved query into the editor (the view asks before replacing unrun text). */
	onOpen: (text: string) => void;
	/** Where the drawer's width is remembered. */
	persistKey: string;
	/** Where saved queries are stored, said plainly. */
	privacyNotice: string;
}

/**
 * The saved-queries drawer for one connection.
 *
 * @param props - {@link SavedQueriesPanelProps}.
 * @returns The drawer.
 */
export function SavedQueriesPanel<F extends string>({ store, endpoint, open, onClose, editorText, onOpen, persistKey, privacyNotice }: SavedQueriesPanelProps<F>): React.ReactElement {
	const prefs = usePrefs();
	const [queries, setQueries] = useState<SavedQuery<F>[]>([]);
	const [name, setName] = useState('');
	const [notice, setNotice] = useState<string | null>(null);
	const [renaming, setRenaming] = useState<{ id: string; name: string } | null>(null);
	const [deleting, setDeleting] = useState<SavedQuery<F> | null>(null);
	const { noun } = store;

	const reload = useCallback(() => setQueries(store.savedQueriesFor(prefs.getPref(store.prefKey), endpoint.key)), [store, prefs, endpoint.key]);
	// Every prefs write hands out a new accessor: follow it in the list, nothing more.
	useEffect(() => {
		if (open) reload();
	}, [open, reload]);
	// Only opening (or another connection) clears a refusal still on screen.
	useEffect(() => {
		if (open) setNotice(null);
	}, [open, endpoint.key]);

	/** Apply one edit; a refusal is shown and read out, never silent. */
	const edit = (change: SavedQueryEdit<F>, done: string): boolean => {
		const refused = store.editSavedQueries(prefs, endpoint.key, change);
		setNotice(refused);
		announce(refused ?? done);
		reload();
		return refused === null;
	};

	const rename = (): void => {
		if (renaming && edit({ action: 'rename', id: renaming.id, name: renaming.name }, 'Renamed')) setRenaming(null);
	};

	const save = (): void => {
		const chosen = name.trim() || store.suggestQueryName(editorText);
		if (edit({ action: 'add', query: store.newSavedQuery(chosen, editorText) }, `Saved as ${chosen}`)) setName('');
	};

	return (
		<>
			<DetailPanel open={open} onClose={onClose} modeless width={440} persistKey={persistKey} title="Saved queries" subtitle={`${endpoint.nodeName} · this connection`}>
				<div style={styles.block}>
					<InputField
						style={styles.field}
						aria-label={`Name for the editor's ${noun}`}
						placeholder={store.suggestQueryName(editorText)}
						value={name}
						maxLength={MAX_SAVED_NAME_CHARS}
						onChange={(event) => setName(event.target.value)}
						onKeyDown={(event) => {
							if (event.key === 'Enter' && !event.nativeEvent.isComposing) save();
						}}
					/>
					<div style={styles.actions}>
						<Button variant="primary" small disabled={editorText.trim() === ''} disabledReason={`The editor holds no ${noun}`} onClick={save}>
							Save editor text
						</Button>
					</div>
					{notice && (
						<div role="alert" style={styles.meta}>
							{notice}
						</div>
					)}
				</div>

				<Section label={`Saved (${queries.length})`}>
					{queries.length === 0 && <EmptyState title="No saved queries" description={`Save the editor's ${noun} to keep it here.`} />}
					{queries.map((query) => (
						<div key={query.id} style={styles.row}>
							{renaming?.id === query.id ? (
								<InputField
									style={styles.field}
									aria-label={`New name for ${query.name}`}
									value={renaming.name}
									maxLength={MAX_SAVED_NAME_CHARS}
									onChange={(event) => setRenaming({ id: query.id, name: event.target.value })}
									onKeyDown={(event) => {
										if (event.key === 'Enter' && !event.nativeEvent.isComposing) rename();
										if (event.key === 'Escape') setRenaming(null);
									}}
								/>
							) : (
								<strong>{query.name}</strong>
							)}
							<span style={styles.text}>{query[store.textField].trim().split('\n')[0]}</span>
							{renaming?.id === query.id ? (
								<div style={styles.actions}>
									<Button variant="primary" small onClick={rename}>
										Save name
									</Button>
									<Button variant="ghost" small onClick={() => setRenaming(null)}>
										Cancel
									</Button>
								</div>
							) : (
								<div style={styles.actions}>
									<Button variant="secondary" small ariaLabel={`Open ${query.name} in the editor`} onClick={() => onOpen(query[store.textField])}>
										Open in editor
									</Button>
									<Button variant="ghost" small ariaLabel={`Rename ${query.name}`} onClick={() => setRenaming({ id: query.id, name: query.name })}>
										Rename
									</Button>
									<Button variant="ghost" small ariaLabel={`Delete ${query.name}`} onClick={() => setDeleting(query)}>
										Delete
									</Button>
								</div>
							)}
						</div>
					))}
				</Section>

				<div style={styles.meta}>{privacyNotice}</div>
			</DetailPanel>

			{deleting && (
				<ConfirmDialog
					title="Delete saved query?"
					message={`Delete “${deleting.name}”? This cannot be undone.`}
					confirmLabel="Delete"
					destructive
					onCancel={() => setDeleting(null)}
					onConfirm={() => {
						edit({ action: 'remove', id: deleting.id }, 'Saved query deleted');
						setDeleting(null);
					}}
				/>
			)}
		</>
	);
}
