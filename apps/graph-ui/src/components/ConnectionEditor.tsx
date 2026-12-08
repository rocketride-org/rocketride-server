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
// CONNECTION EDITOR — the picker landing (add or edit one graph connection)
// =============================================================================
//
// A name and a graph node picked from the caller's pipes (the shared pipe
// picker, filtered to the `graph` classType). Save writes the record through
// `commit`: the store in the realm that owns the list, or the controller's
// save op from a dev-tool frame. The editor closes only once the write landed.
// =============================================================================

import React, { useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Banner, Button, ContentHeader } from 'shell';
import { PipePicker } from 'shared/components/pipe-picker';
import { GRAPH_CLASS_TYPE, endpointFromChoice, newConnectionId, upsertSavedConnection } from '../connect';
import type { GraphEndpoint, SavedGraphConnection } from '../connect';

const styles = {
	root: { display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0, minWidth: 0 } as CSSProperties,
	scroll: { flex: 1, minHeight: 0, overflowY: 'auto', padding: '16px 24px 24px' } as CSSProperties,
	field: { display: 'flex', flexDirection: 'column', gap: 6, marginBottom: 16 } as CSSProperties,
	label: { fontSize: 11, fontWeight: 600, textTransform: 'uppercase', letterSpacing: '0.5px', color: 'var(--rr-text-secondary)' } as CSSProperties,
	input: {
		maxWidth: 560,
		padding: '6px 10px',
		border: '1px solid var(--rr-border)',
		background: 'var(--rr-bg-input)',
		color: 'var(--rr-text-primary)',
		borderRadius: 4,
		fontSize: 13,
		fontFamily: 'var(--rr-font-family)',
	} as CSSProperties,
	chosen: { fontSize: 13, color: 'var(--rr-text-primary)', marginBottom: 8 } as CSSProperties,
	banner: { maxWidth: 560, marginBottom: 12 } as CSSProperties,
};

/** The PipePicker filter: only nodes of the `graph` classType are listed. */
export const GRAPH_PICKER_FILTER = { interfaceType: GRAPH_CLASS_TYPE, interfaceLabel: 'graph' } as const;

/** Props for {@link ConnectionEditor}. */
export interface ConnectionEditorProps {
	/** The connection being edited, or null to add one. */
	editing: SavedGraphConnection | null;
	/** Close the editor document. */
	onClose: () => void;
	/** Runs once a save landed, with the saved record. */
	onSaved?: (saved: SavedGraphConnection) => void;
	/** Where the save is written (default: this realm's store). */
	commit?: (conn: SavedGraphConnection) => Promise<void>;
}

/**
 * The add/edit form as a document page.
 *
 * @param props - {@link ConnectionEditorProps}.
 */
const ConnectionEditor: React.FC<ConnectionEditorProps> = ({ editing, onClose, onSaved, commit = upsertSavedConnection }) => {
	const [name, setName] = useState(editing?.name ?? '');
	const [chosen, setChosen] = useState<GraphEndpoint | null>(null);
	const [error, setError] = useState('');
	const [saving, setSaving] = useState(false);
	// One id per editor session: a save retried after a failed write replaces, never duplicates.
	const recordId = useRef(editing?.id ?? newConnectionId());
	const saved = editing ? { address: editing.address, nodeId: editing.nodeId } : null;

	const save = async (): Promise<void> => {
		if (saving) return;
		if (!chosen && !editing) {
			setError('Choose a graph node.');
			return;
		}
		const record: SavedGraphConnection = chosen
			? { id: recordId.current, name: name.trim() || chosen.nodeName, address: chosen.address, pipelineName: chosen.pipelineName, nodeId: chosen.nodeId }
			: { ...editing!, name: name.trim() || editing!.name };
		setSaving(true);
		setError('');
		try {
			await commit(record);
		} catch (err) {
			setError(`The connection could not be saved to your workspace settings: ${err instanceof Error ? err.message : String(err)}`);
			setSaving(false);
			return;
		}
		setSaving(false);
		onSaved?.(record);
		onClose();
	};

	const actions = (
		<>
			<Button variant="primary" onClick={() => { void save(); }} disabled={saving || (!chosen && !editing)}>{saving ? 'Saving…' : 'Save'}</Button>
			<Button variant="ghost" onClick={onClose} disabled={saving}>Cancel</Button>
		</>
	);

	return (
		<div style={styles.root}>
			<ContentHeader title={editing ? `Edit ${editing.name}` : 'New Connection'} subtitle="Connect to a graph database through a pipeline node" actions={actions} />
			<div style={styles.scroll}>
				{error && <div style={styles.banner}><Banner variant="error">{error}</Banner></div>}
				<label style={styles.field}>
					<span style={styles.label}>Name</span>
					<input style={styles.input} value={name} placeholder="Defaults to the node name" onChange={(e) => setName(e.target.value)} />
				</label>
				<div style={styles.field}>
					<span style={styles.label}>Graph node</span>
					{chosen && <div style={styles.chosen}>{chosen.nodeName} · {chosen.pipelineName} ({chosen.address})</div>}
					{!chosen && saved && <div style={styles.chosen}>Currently {saved.nodeId} on {saved.address}; choose another node below to rebind.</div>}
					<PipePicker
						{...GRAPH_PICKER_FILTER}
						title=""
						chooseLabel="Use"
						writeLink={false}
						selected={chosen ? { address: chosen.address, nodeId: chosen.nodeId } : saved}
						onChoose={(choice) => { setError(''); setChosen(endpointFromChoice(choice)); }}
					/>
				</div>
			</div>
		</div>
	);
};

export default ConnectionEditor;
