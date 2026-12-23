// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * StagedRemovals: the documents picked for the trash, until they are moved
 * there together. Nothing is sent before the person confirms, and nothing here
 * removes a document for good.
 */

import React, { useEffect, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Banner, Button, ConfirmDialog, useShellConnection } from 'shell';
import { announce } from 'shared/explorer';
import { moveDocuments } from '../connect';
import type { SavedVectorConnection, VectorDocument, WriteAccess } from '../connect';
import { countOf } from './DocumentGrid';
import { READ_ONLY } from './useWriteAccess';

const styles = {
	bar: { display: 'flex', alignItems: 'center', gap: 8, padding: '8px 12px', border: '1px solid var(--rr-border)', borderRadius: 8, color: 'var(--rr-text-primary)' } as CSSProperties,
	count: { flex: 1 } as CSSProperties,
	names: { margin: '8px 0', paddingLeft: 20, overflowWrap: 'anywhere' } as CSSProperties,
};

/** The documents the confirmation names; more are counted. */
const NAMED = 5;

/** What the bar shows and does. */
export interface StagedRemovalsProps {
	conn: SavedVectorConnection;
	/** The staged documents, in the order they were staged. */
	staged: VectorDocument[];
	/** Whether the node takes writes. */
	access: WriteAccess;
	/** Takes documents off the list. */
	onUnstage: (ids: ReadonlySet<string>) => void;
	/** Called with the documents that were moved. */
	onMoved: (ids: ReadonlySet<string>) => void;
	/** Called when what the store lists may have changed. */
	onChanged: () => void;
}

/**
 * The bar; nothing while no document is staged and none was just moved.
 *
 * @param props - {@link StagedRemovalsProps}.
 */
const StagedRemovals: React.FC<StagedRemovalsProps> = ({ conn, staged, access, onUnstage, onMoved, onChanged }) => {
	const { client } = useShellConnection();
	const [asking, setAsking] = useState(false);
	const [moving, setMoving] = useState(false);
	const [failure, setFailure] = useState('');
	const [done, setDone] = useState('');
	const outcome = useRef<HTMLDivElement>(null);

	// The bar takes the focused button along when it goes: the focus stays with what became of it.
	useEffect(() => {
		if (done && document.activeElement === document.body) outcome.current?.focus();
	}, [done]);

	const move = async (): Promise<void> => {
		setAsking(false);
		if (!client) return;
		const ids = staged.map((doc) => doc.object_id);
		setMoving(true);
		setFailure('');
		setDone('');
		try {
			if (await moveDocuments(client, conn, 'soft_delete', ids)) {
				const sentence = `${countOf(ids.length)} moved to the trash.`;
				setDone(sentence);
				announce(sentence);
				onMoved(new Set(ids));
			} else setFailure('Nothing was moved: the store found none of these documents.');
			onChanged();
		} catch (err) {
			setFailure(err instanceof Error ? err.message : String(err));
		}
		setMoving(false);
	};

	const undo = (docs: VectorDocument[]): void => {
		setFailure('');
		onUnstage(new Set(docs.map((doc) => doc.object_id)));
		announce(`${staged.length - docs.length} staged for the trash.`);
	};

	const busy = moving ? 'Moving…' : undefined;
	const why = busy ?? (access === 'read-only' ? READ_ONLY : undefined);
	if (staged.length === 0) return done ? <div ref={outcome} tabIndex={-1}>{done} You can restore from the Trash tab.</div> : null;
	return (
		<>
			{failure && <Banner variant="error">{failure}</Banner>}
			<div role="group" aria-label="Staged for the trash" style={styles.bar}>
				<span style={styles.count}>{countOf(staged.length)} staged for the trash</span>
				<Button small variant="secondary" disabled={!!busy} disabledReason={busy} onClick={() => undo(staged.slice(-1))}>Undo</Button>
				{staged.length > 1 && <Button small variant="secondary" disabled={!!busy} disabledReason={busy} onClick={() => undo(staged)}>Undo all</Button>}
				<Button small disabled={!!why} disabledReason={why} onClick={() => setAsking(true)}>Move to trash</Button>
			</div>
			{asking && (
				<ConfirmDialog
					title={`Move ${countOf(staged.length)} to the trash?`}
					message={(
						<>
							<ul style={styles.names}>
								{staged.slice(0, NAMED).map((doc) => <li key={doc.object_id}>{doc.parent || doc.object_id}</li>)}
								{staged.length > NAMED && <li>and {(staged.length - NAMED).toLocaleString()} more</li>}
							</ul>
							Searches no longer find them. Their chunks are kept, and you can restore them from the Trash tab.
						</>
					)}
					confirmLabel="Move to trash"
					onConfirm={() => void move()}
					onCancel={() => setAsking(false)}
				/>
			)}
		</>
	);
};

export default StagedRemovals;
