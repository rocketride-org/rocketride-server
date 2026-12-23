// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * TrashPage: the documents in a store's trash, one page of rows at a time, and
 * the way back for the ticked ones. It reads when it opens (and after a
 * reconnect or an edit), on Previous and Next, on Refresh, and after a restore,
 * never on a timer.
 */

import React, { useCallback, useState } from 'react';
import type { CSSProperties } from 'react';
import { Banner, Button, EmptyState, useShellConnection } from 'shell';
import { announce } from 'shared/explorer';
import type { ExplorerClient } from 'shared/explorer';
import { DOCUMENTS_PER_PAGE, readDocuments, restoreDocuments } from '../connect';
import type { DocumentPage, SavedVectorConnection, VectorDocument } from '../connect';
import { VectorIcon } from '../icons';
import DocumentGrid, { positionOf, saidOf } from './DocumentGrid';
import Page from './Page';
import { Pager, usePagedRead, useSaid } from './paging';
import { READ_ONLY, useWriteAccess } from './useWriteAccess';

const styles = {
	body: { display: 'flex', flexDirection: 'column', gap: 12, height: '100%' } as CSSProperties,
	count: { alignSelf: 'center', fontSize: 12.5, whiteSpace: 'nowrap', color: 'var(--rr-text-secondary)' } as CSSProperties,
};

/** No row ticked. */
const NONE: ReadonlySet<string> = new Set();

/** The ticked rows, with the page they are on: another page starts with none. */
interface Picked {
	page: DocumentPage;
	ids: ReadonlySet<string>;
}

/**
 * A connection's Trash page.
 *
 * @param props.conn - The saved connection.
 * @param props.turn - The writes so far: another one reads the page again.
 * @param props.onChanged - Called after a restore.
 */
const TrashPage: React.FC<{ conn: SavedVectorConnection; turn: number; onChanged: () => void }> = ({ conn, turn, onChanged }) => {
	const { client } = useShellConnection();
	const read = useCallback((from: ExplorerClient, offset: number) => readDocuments(from, conn, offset, { trashed: true }), [conn]);
	const { isConnected, page, error, reading, go, again } = usePagedRead(read, undefined, turn);
	const { access, ask } = useWriteAccess(conn);
	const [picked, setPicked] = useState<Picked | null>(null);
	const [restoring, setRestoring] = useState(false);
	const [failure, setFailure] = useState('');
	const [done, setDone] = useState('');

	useSaid(page, turn, (read) => (read?.total === 0 ? 'The trash is empty.' : saidOf(read)));

	const ids = picked !== null && picked.page === page ? picked.ids : NONE;
	const tick = ({ object_id: id }: VectorDocument): void => {
		if (!page) return;
		const next = new Set(ids);
		if (!next.delete(id)) next.add(id);
		setPicked({ page, ids: next });
		announce(`${next.size} selected.`);
	};

	const restore = async (): Promise<void> => {
		if (!client || !page) return;
		setRestoring(true);
		setFailure('');
		setDone('');
		try {
			if (await restoreDocuments(client, conn, [...ids])) {
				const sentence = `${ids.size} ${ids.size === 1 ? 'document' : 'documents'} restored.`;
				setPicked(null);
				setDone(sentence);
				announce(sentence);
				// Nothing is left of a page that was restored whole.
				if (ids.size === page.documents.length) go(Math.max(0, page.offset - DOCUMENTS_PER_PAGE));
			} else setFailure('Nothing was restored: the store found none of these documents.');
			onChanged();
		} catch (err) {
			setFailure(err instanceof Error ? err.message : String(err));
		}
		setRestoring(false);
	};

	const refresh = (): void => {
		setFailure('');
		setDone('');
		again();
		ask();
	};

	const why = restoring ? 'Restoring…'
		: access === 'read-only' ? READ_ONLY
			: ids.size === 0 ? 'Select the documents to restore.'
				: reading ? 'Loading…' : undefined;

	let content: React.ReactNode = null;
	if (page === null) content = saidOf(page);
	else if (page?.total === 0 && page.documents.length === 0) {
		content = <EmptyState icon={<VectorIcon />} title="The trash is empty" description="A document in the trash keeps its chunks but is not found by a search, until it is restored." />;
	} else if (page) {
		content = <DocumentGrid title="Trash" page={page} onOpen={tick} ticks={{ ids, onTick: tick }} />;
	} else if (!error) content = 'Loading…';

	return (
		<Page
			title={conn.name}
			subtitle={`${conn.storeNodeId} on ${conn.address}`}
			actions={isConnected && (
				<>
					{page && (
						<>
							{page.total > 0 && <Pager label="Trash pages" at={positionOf(page)} size={DOCUMENTS_PER_PAGE} reading={reading} onGo={go} />}
							<span style={styles.count}>{ids.size} selected</span>
							<Button disabled={why !== undefined} disabledReason={why} onClick={() => void restore()}>Restore</Button>
						</>
					)}
					<Button variant="secondary" disabled={reading} disabledReason="Loading…" onClick={refresh}>{error ? 'Try again' : 'Refresh'}</Button>
				</>
			)}
		>
			{isConnected ? (
				<div style={styles.body}>
					{error && <Banner variant="error">{error}</Banner>}
					{failure && <Banner variant="error">{failure}</Banner>}
					{done && <div>{done}</div>}
					{content}
				</div>
			) : 'Not connected to a server.'}
		</Page>
	);
};

export default TrashPage;
