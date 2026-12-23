// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Connection editor: a name and a store node picked from the caller's pipes.
 * It closes only once the save landed; a failed one stays on screen.
 */

import React, { useMemo, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Banner, Button, ContentHeader, useShellConnection } from 'shell';
import { PipePicker } from 'shared/components/pipe-picker';
import type { IPipeChoice } from 'shared/components/pipe-picker';
import { newConnectionId } from 'shared/explorer';
import { STORE_CLASS_TYPE, connectionFromChoice, pickerClient, upsertSavedConnection, useDeletingConnections } from '../connect';
import type { SavedVectorConnection } from '../connect';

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

/** Props for {@link ConnectionEditor}. */
export interface ConnectionEditorProps {
	/** The connection being edited, or null to add one. */
	editing: SavedVectorConnection | null;
	/** Close the editor document. */
	onClose: () => void;
	/** Runs once a save landed, with the saved record. */
	onSaved: (saved: SavedVectorConnection) => void;
}

/**
 * The add/edit form as a document page.
 *
 * @param props - {@link ConnectionEditorProps}.
 */
const ConnectionEditor: React.FC<ConnectionEditorProps> = ({ editing, onClose, onSaved }) => {
	const { client, isConnected } = useShellConnection();
	const picker = useMemo(() => (client && isConnected ? pickerClient(client) : null), [client, isConnected]);
	const [name, setName] = useState(editing?.name ?? '');
	const [chosen, setChosen] = useState<IPipeChoice | null>(null);
	const [error, setError] = useState('');
	const [saving, setSaving] = useState(false);
	// One id per editor: a save retried after a failed write replaces, never duplicates.
	const [recordId] = useState(() => editing?.id ?? newConnectionId());
	// A save queued behind the delete would bring the connection back.
	const beingDeleted = useDeletingConnections().has(recordId);
	// Set before the first await, so a second click in the same render sends nothing.
	const inFlight = useRef(false);

	const record = chosen
		? connectionFromChoice(chosen, recordId, name)
		: editing && { ...editing, name: name.trim() || editing.name };

	const save = async (): Promise<void> => {
		if (!record || beingDeleted || inFlight.current) return;
		inFlight.current = true;
		setSaving(true);
		setError('');
		try {
			await upsertSavedConnection(record);
		} catch (err) {
			setError(`The connection could not be saved: ${err instanceof Error ? err.message : String(err)}`);
			return;
		} finally {
			inFlight.current = false;
			setSaving(false);
		}
		onSaved(record);
		onClose();
	};

	const actions = (
		<>
			<Button onClick={() => { void save(); }} disabled={saving || beingDeleted || !record}>{saving ? 'Saving…' : 'Save'}</Button>
			<Button variant="ghost" onClick={onClose} disabled={saving}>Cancel</Button>
		</>
	);

	return (
		<div style={styles.root}>
			<ContentHeader title={editing ? `Edit ${editing.name}` : 'New Connection'} subtitle="Connect to a vector store in one of your pipelines" actions={actions} />
			<div style={styles.scroll}>
				{beingDeleted && <div style={styles.banner}><Banner variant="info">This connection is being deleted, so it cannot be saved.</Banner></div>}
				{error && <div style={styles.banner}><Banner variant="error">{error}</Banner></div>}
				<label style={styles.field}>
					<span style={styles.label}>Name</span>
					<input style={styles.input} value={name} placeholder="Defaults to the node name" onChange={(e) => setName(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) void save(); }} />
				</label>
				<div style={styles.field}>
					<span style={styles.label}>Store node</span>
					{chosen && <div style={styles.chosen}>{chosen.nodeName} · {chosen.pipeName} ({chosen.address})</div>}
					{!chosen && editing && <div style={styles.chosen}>Currently {editing.storeNodeId} on {editing.address}; choose another node below to rebind.</div>}
					<PipePicker
						client={picker}
						interfaceType={STORE_CLASS_TYPE}
						interfaceLabel="vector store"
						title=""
						chooseLabel="Use"
						writeLink={false}
						selected={chosen ?? (editing && { address: editing.address, nodeId: editing.storeNodeId })}
						onChoose={(choice) => { setError(''); setChosen(choice); }}
					/>
				</div>
			</div>
		</div>
	);
};

export default ConnectionEditor;
