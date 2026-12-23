// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * DocumentsPage: the documents of a connection's store, one page of rows at a
 * time, beside the folders they were stored under. It reads when it opens (and
 * after a reconnect or an edit), on Previous and Next, on a choice of folder
 * and on Refresh, never on a timer. A click or Enter on a row opens the
 * document's chunks.
 */

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import type { CSSProperties } from 'react';
import { Banner, Button, Card, DataGrid, EmptyState, InputField } from 'shell';
import type { GridCellComponent, GridColumnDefinition } from 'shell';
import { announce } from 'shared/explorer';
import type { ExplorerClient } from 'shared/explorer';
import { DOCUMENTS_PER_PAGE, PATHS_PER_CALL, readDocuments, readPaths } from '../connect';
import type { DocumentPage, SavedVectorConnection, VectorDocument } from '../connect';
import { VectorIcon } from '../icons';
import ChunkDrawer from './ChunkDrawer';
import FolderRail from './FolderRail';
import Page from './Page';
import { Pager, rangeOf, usePagedRead } from './paging';
import type { PagePosition } from './paging';

const styles = {
	body: { display: 'flex', gap: 16, height: '100%' } as CSSProperties,
	list: { display: 'flex', flexDirection: 'column', gap: 12, flex: 1, minWidth: 0 } as CSSProperties,
	filter: { display: 'flex', alignItems: 'center', gap: 12 } as CSSProperties,
	filterField: { flex: '0 1 280px', minWidth: 0 } as CSSProperties,
	grid: { flex: 1, minHeight: 200 } as CSSProperties,
};

/** A cell whose tooltip is its whole value, for one the column cuts off. An element, because the grid draws a string as HTML. */
const whole = (cell: GridCellComponent): HTMLElement => {
	const value = String(cell.getValue() ?? '');
	const el = document.createElement('span');
	el.textContent = value;
	el.title = value;
	return el;
};

// Sorting or filtering here would only reach the rows on the page, so the headers offer neither.
const COLUMNS: GridColumnDefinition[] = [
	{ title: 'Parent path', field: 'parent', formatter: whole, rrDescription: 'The path the document was stored under', widthGrow: 3, headerSort: false, rrNoPopup: true },
	{ title: 'Object ID', field: 'object_id', formatter: whole, rrDescription: 'The id the store knows the document by', widthGrow: 3, headerSort: false, rrNoPopup: true },
	{ title: 'Chunks', field: 'chunk_count', rrDescription: 'The pieces the document was split into', widthGrow: 1, hozAlign: 'right', headerHozAlign: 'right', headerSort: false, rrNoPopup: true },
];

const CANNOT_LIST = 'This store does not list documents.';

/** The grid tells rows apart by the document's own id. */
const GRID_OPTIONS = { index: 'object_id' };

/** Where a page of documents sits. */
const positionOf = (page: DocumentPage): PagePosition => ({ offset: page.offset, count: page.documents.length, total: page.total, hasMore: page.has_more });

/** Whether a document's path or id holds the words, in any case. */
const holds = (doc: VectorDocument, words: string): boolean => [doc.parent ?? '', doc.object_id].some((value) => value.toLowerCase().includes(words));

/**
 * A connection's Documents page.
 *
 * @param props.conn - The saved connection.
 */
const DocumentsPage: React.FC<{ conn: SavedVectorConnection }> = ({ conn }) => {
	// The path chosen in the rail; undefined for all documents.
	const [path, setPath] = useState<string>();
	const read = useCallback((client: ExplorerClient, offset: number) => readDocuments(client, conn, offset, path), [conn, path]);
	const { isConnected, page, error, reading, go, again, restart } = usePagedRead(read);
	// Its page is all the paths so far, so its offset is how many it already had.
	const readFolders = useCallback((client: ExplorerClient, had: number) => readPaths(client, conn, had + PATHS_PER_CALL), [conn]);
	const folders = usePagedRead(readFolders);
	const [filter, setFilter] = useState('');
	const [opened, setOpened] = useState<VectorDocument | null>(null);

	useEffect(() => {
		if (page === null) announce(CANNOT_LIST);
		else if (page) announce(page.total === 0 ? 'No documents.' : `Documents ${rangeOf(positionOf(page))}.`);
	}, [page]);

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

	let content: React.ReactNode = null;
	if (page === null) content = CANNOT_LIST;
	else if (page?.total === 0 && page.documents.length === 0) {
		content = path !== undefined ? <EmptyState icon={<VectorIcon />} title="No documents" description={`Nothing is stored under exactly "${path}" now.`} /> : (
			<EmptyState
				icon={<VectorIcon />}
				title="No documents"
				description="Send files to the source of this pipeline that feeds the store, such as its dropper, then press Refresh."
			/>
		);
	} else if (page) {
		content = (
			<>
				<div style={styles.filter}>
					<InputField type="search" style={styles.filterField} value={filter} placeholder="Path or object ID" aria-label="Filter loaded rows only" onChange={(e) => setFilter(e.target.value)} />
					<span>{words ? `${documents.length} of ${page.documents.length} loaded rows. The store was not searched.` : 'Filters the loaded rows only.'}</span>
				</div>
				<div style={styles.grid}>
					<Card noBodyPadding fill>
						{/* Each page is a grid of its own, so it opens at its first row. */}
						<DataGrid<VectorDocument>
							key={page.offset}
							title="Documents"
							noSearch
							noExport
							paginate={false}
							height="100%"
							columns={COLUMNS}
							data={documents}
							options={GRID_OPTIONS}
							emptyTitle={page.documents.length > 0 ? 'No loaded row matches' : 'No documents on this page'}
							emptyDescription={page.documents.length > 0 ? 'Other pages may hold a match.' : 'The store holds fewer documents than before. Press Previous.'}
							onRowClick={setOpened}
							onRowActivate={setOpened}
						/>
					</Card>
				</div>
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
					{page && page.total > 0 && <Pager label="Document pages" at={positionOf(page)} size={DOCUMENTS_PER_PAGE} reading={reading} onGo={go} />}
					<Button variant="secondary" disabled={reading} disabledReason="Loading…" onClick={() => { again(); folders.again(); }}>{error ? 'Try again' : 'Refresh'}</Button>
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
						{content}
					</div>
				</div>
			) : 'Not connected to a server.'}
			{opened && <ChunkDrawer key={opened.object_id} conn={conn} document={opened} onClose={() => setOpened(null)} />}
		</Page>
	);
};

export default DocumentsPage;
