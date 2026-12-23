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
import { Banner, Button, useShellConnection } from 'shell';
import { announce } from 'shared/explorer';
import { moveDocuments } from '../connect';
import type { SavedVectorConnection, VectorDocument, WriteAccess } from '../connect';
import AskAbout from './AskAbout';
import { countOf } from './DocumentGrid';
import { READ_ONLY } from './useWriteAccess';

const styles = {
	bar: { display: 'flex', alignItems: 'center', gap: 8, padding: '8px 12px', border: '1px solid var(--rr-border)', borderRadius: 8, color: 'var(--rr-text-primary)' } as CSSProperties,
	count: { flex: 1 } as CSSProperties,
};

/** What the bar shows and does. */
export interface StagedRemovalsProps {
	conn: SavedVectorConnection;
	/** The staged documents, in the order they were staged. */
	staged: VectorDocument[];
	/** Whether the node takes writes. */
	access: WriteAccess;
	/** The reads of the page's list so far, other than for paging. A move makes one more; what it did is said until the next. */
	round: number;
	/** Whether a move is on its way. */
	moving: boolean;
	onMoving: (moving: boolean) => void;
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
const StagedRemovals: React.FC<StagedRemovalsProps> = ({ conn, staged, access, round, moving, onMoving, onUnstage, onMoved, onChanged }) => {
	const { client } = useShellConnection();
	const [asking, setAsking] = useState(false);
	const [failure, setFailure] = useState('');
	const [last, setLast] = useState({ sentence: '', round: 0 });
	const done = last.round === round ? last.sentence : '';
	// The page can be another one by the time the move is done.
	const moved = useRef(onMoved);
	moved.current = onMoved;
	const outcome = useRef<HTMLDivElement>(null);

	// The bar takes the focused button along when it goes: the focus stays with what became of it.
	useEffect(() => {
		if (done && document.activeElement === document.body) outcome.current?.focus();
	}, [done]);

	// What was moved before is old news once something else is staged.
	const some = staged.length > 0;
	useEffect(() => {
		if (some) setLast({ sentence: '', round: 0 });
	}, [some]);

	const move = async (): Promise<void> => {
		setAsking(false);
		if (!client) return;
		const ids = staged.map((doc) => doc.object_id);
		onMoving(true);
		setFailure('');
		try {
			if (await moveDocuments(client, conn, 'soft_delete', ids)) {
				const sentence = `${countOf(ids.length)} moved to the trash.`;
				setLast({ sentence, round: round + 1 });
				announce(sentence);
				moved.current(new Set(ids));
			} else setFailure('Nothing was moved: the store found none of these documents.');
			onChanged();
		} catch (err) {
			setFailure(err instanceof Error ? err.message : String(err));
		}
		onMoving(false);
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
				<AskAbout
					title={`Move ${countOf(staged.length)} to the trash?`}
					documents={staged}
					confirmLabel="Move to trash"
					onConfirm={() => void move()}
					onCancel={() => setAsking(false)}
				>
					Searches no longer find them. Their chunks are kept, and you can restore them from the Trash tab.
				</AskAbout>
			)}
		</>
	);
};

export default StagedRemovals;
