// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * DocumentsPage: the documents of a connection's store, one page of rows at a
 * time, beside the folders they were stored under. It reads when it opens (and
 * after a reconnect or an edit), on Previous and Next, on a choice of folder
 * and on Refresh, never on a timer. A click or Enter on a row opens the
 * document's chunks; its box stages the document for the trash. Files are
 * uploaded above the list.
 */

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import type { CSSProperties } from 'react';
import { Banner, Button, EmptyState, InputField } from 'shell';
import { announce } from 'shared/explorer';
import type { ExplorerClient } from 'shared/explorer';
import { DOCUMENTS_PER_PAGE, PATHS_PER_CALL, readDocuments, readPaths } from '../connect';
import type { SavedVectorConnection, VectorDocument } from '../connect';
import { VectorIcon } from '../icons';
import ChunkDrawer from './ChunkDrawer';
import DocumentGrid, { positionOf, saidOf } from './DocumentGrid';
import FolderRail from './FolderRail';
import Page from './Page';
import { Pager, offsetAfter, usePagedRead, useSaid } from './paging';
import StagedRemovals from './StagedRemovals';
import UploadPanel from './UploadPanel';
import { useUploads } from './useUploads';
import { useFeeds, useWriteAccess } from './useWriteAccess';

const styles = {
	body: { display: 'flex', gap: 16, height: '100%' } as CSSProperties,
	list: { display: 'flex', flexDirection: 'column', gap: 12, flex: 1, minWidth: 0 } as CSSProperties,
	filter: { display: 'flex', alignItems: 'center', gap: 12 } as CSSProperties,
	filterField: { flex: '0 1 280px', minWidth: 0 } as CSSProperties,
};

/** Whether a document's path or id holds the words, in any case. */
const holds = (doc: VectorDocument, words: string): boolean => [doc.parent ?? '', doc.object_id].some((value) => value.toLowerCase().includes(words));

/**
 * A connection's Documents page.
 *
 * @param props.conn - The saved connection.
 * @param props.turn - The writes so far: another one reads the page and the folders again.
 * @param props.onChanged - Called after documents moved to the trash, or were uploaded.
 */
const DocumentsPage: React.FC<{ conn: SavedVectorConnection; turn: number; onChanged: () => void }> = ({ conn, turn, onChanged }) => {
	// The path chosen in the rail; undefined for all documents.
	const [path, setPath] = useState<string>();
	const read = useCallback((client: ExplorerClient, offset: number) => readDocuments(client, conn, offset, { path }), [conn, path]);
	const { isConnected, page, error, reading, go, again, restart } = usePagedRead(read, undefined, turn);
	// Its page is all the paths so far, so its offset is how many it already had.
	const readFolders = useCallback((client: ExplorerClient, had: number) => readPaths(client, conn, had + PATHS_PER_CALL), [conn]);
	const folders = usePagedRead(readFolders, undefined, turn);
	const [filter, setFilter] = useState('');
	const [opened, setOpened] = useState<VectorDocument | null>(null);

	const { access, ask } = useWriteAccess(conn);
	const { feeds, askFeeds } = useFeeds(conn);
	const uploads = useUploads(conn, onChanged);
	// In the order they were staged. They stay while other pages, folders and tabs are shown.
	const [staged, setStaged] = useState<VectorDocument[]>([]);
	const [moving, setMoving] = useState(false);
	const [refreshed, setRefreshed] = useState(0);
	const stagedIds = useMemo(() => new Set(staged.map((doc) => doc.object_id)), [staged]);

	useSaid(page, turn, saidOf);

	const known = useMemo(() => new Set([...(page?.documents ?? []).map((doc) => doc.parent ?? ''), ...(folders.page?.paths ?? [])]), [page, folders.page]);
	const words = filter.trim().toLowerCase();
	const documents = useMemo(() => (page?.documents ?? []).filter((doc) => holds(doc, words)), [page, words]);

	/** Lists the documents of one path, or all of them. */
	const choose = (next: string | undefined): void => {
		setPath(next);
		restart();
	};

	// With no path left there is no rail to go back with, and what the store still holds has no path.
	const lost = path !== undefined && folders.page?.paths.length === 0;
	useEffect(() => {
		if (!lost) return;
		setPath(undefined);
		restart();
	}, [lost, restart]);

	const unstage = (ids: ReadonlySet<string>): void => setStaged((all) => all.filter((doc) => !ids.has(doc.object_id)));

	const tick = (doc: VectorDocument): void => {
		const was = stagedIds.has(doc.object_id);
		if (was) unstage(new Set([doc.object_id]));
		else setStaged((all) => [...all, doc]);
		announce(`${staged.length + (was ? -1 : 1)} staged for the trash.`);
	};

	const moved = (ids: ReadonlySet<string>): void => {
		unstage(ids);
		if (!page) return;
		// Of the chosen path, only its own documents left the list.
		const gone = staged.filter((doc) => ids.has(doc.object_id) && (path === undefined || doc.parent === path)).length;
		const next = offsetAfter(positionOf(page), gone, DOCUMENTS_PER_PAGE);
		if (next !== page.offset) go(next);
	};

	let content: React.ReactNode = null;
	if (page === null) content = saidOf(page);
	else if (page?.total === 0 && page.documents.length === 0) {
		content = path !== undefined ? <EmptyState icon={<VectorIcon />} title="No documents" description={`Nothing is stored under exactly "${path}" now.`} /> : (
			<EmptyState
				icon={<VectorIcon />}
				title="No documents"
				description={feeds && 'sources' in feeds && feeds.sources.length > 0 && access !== 'read-only' ? 'Upload files above.' : 'Send files to the source of this pipeline that feeds the store, such as its dropper, then press Refresh.'}
			/>
		);
	} else if (page) {
		content = (
			<>
				<div style={styles.filter}>
					<InputField type="search" style={styles.filterField} value={filter} placeholder="Path or object ID" aria-label="Filter loaded rows only" onChange={(e) => setFilter(e.target.value)} />
					<span>{words ? `${documents.length} of ${page.documents.length} loaded rows. The store was not searched.` : 'Filters the loaded rows only.'}</span>
				</div>
				<DocumentGrid
					title="Documents"
					page={page}
					documents={documents}
					emptyTitle={page.documents.length > 0 ? 'No loaded row matches' : undefined}
					emptyDescription={page.documents.length > 0 ? 'Other pages may hold a match.' : undefined}
					onOpen={setOpened}
					ticks={{ ids: stagedIds, onTick: tick, disabled: moving }}
				/>
			</>
		);
	} else if (!error) content = 'Loading…';

	// A store that lists nothing has no folders to choose. A failure waits for a first page: until then the page's own says enough.
	const railed = page !== null && (folders.page ? folders.page.paths.length > 0 : page !== undefined && folders.error !== '');

	return (
		<Page
			title={conn.name}
			subtitle={`${conn.storeNodeId} on ${conn.address}`}
			actions={isConnected && (
				<>
					{page && page.total > 0 && <Pager label="Document pages" at={positionOf(page)} size={DOCUMENTS_PER_PAGE} reading={reading || moving} onGo={go} />}
					<Button variant="secondary" disabled={reading} disabledReason="Loading…" onClick={() => { again(); folders.again(); ask(); askFeeds(); setRefreshed((n) => n + 1); }}>{error ? 'Try again' : 'Refresh'}</Button>
				</>
			)}
		>
			{isConnected ? (
				<div style={styles.body}>
					{railed && (
						<FolderRail
							paths={folders.page?.paths ?? []}
							more={folders.page?.more ?? false}
							error={folders.error}
							reading={folders.reading}
							chosen={path}
							onChoose={choose}
							onMore={() => folders.go(folders.page?.paths.length ?? 0)}
						/>
					)}
					<div style={styles.list}>
						{error && <Banner variant="error">{error}</Banner>}
						<UploadPanel feeds={feeds} access={access} uploads={uploads} known={known} />
						{content}
						<StagedRemovals conn={conn} staged={staged} access={access} round={turn + refreshed} moving={moving} onMoving={setMoving} onUnstage={unstage} onMoved={moved} onChanged={onChanged} />
					</div>
				</div>
			) : 'Not connected to a server.'}
			{opened && <ChunkDrawer key={opened.object_id} conn={conn} document={opened} onClose={() => setOpened(null)} />}
		</Page>
	);
};

export default DocumentsPage;
