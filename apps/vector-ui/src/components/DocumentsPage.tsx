// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * DocumentsPage: the documents of a connection's store, one page of rows at a
 * time. It reads when it opens (and after a reconnect or an edit), on Previous
 * and Next, and on Refresh, never on a timer. A click or Enter on a row opens
 * the document's chunks.
 */

import React, { useCallback, useEffect, useState } from 'react';
import type { CSSProperties } from 'react';
import { Banner, Button, Card, DataGrid, EmptyState } from 'shell';
import type { GridCellComponent, GridColumnDefinition } from 'shell';
import { announce } from 'shared/explorer';
import type { ExplorerClient } from 'shared/explorer';
import { DOCUMENTS_PER_PAGE, readDocuments } from '../connect';
import type { DocumentPage, SavedVectorConnection, VectorDocument } from '../connect';
import { VectorIcon } from '../icons';
import ChunkDrawer from './ChunkDrawer';
import Page from './Page';
import { Pager, rangeOf, usePagedRead } from './paging';
import type { PagePosition } from './paging';

const styles = {
	body: { display: 'flex', flexDirection: 'column', gap: 12, height: '100%' } as CSSProperties,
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

/**
 * A connection's Documents page.
 *
 * @param props.conn - The saved connection.
 */
const DocumentsPage: React.FC<{ conn: SavedVectorConnection }> = ({ conn }) => {
	const read = useCallback((client: ExplorerClient, offset: number) => readDocuments(client, conn, offset), [conn]);
	const { isConnected, page, error, reading, go, again } = usePagedRead(read);
	const [opened, setOpened] = useState<VectorDocument | null>(null);

	useEffect(() => {
		if (page === null) announce(CANNOT_LIST);
		else if (page) announce(page.total === 0 ? 'No documents.' : `Documents ${rangeOf(positionOf(page))}.`);
	}, [page]);

	let content: React.ReactNode = null;
	if (page === null) content = CANNOT_LIST;
	else if (page?.total === 0 && page.documents.length === 0) {
		content = (
			<EmptyState
				icon={<VectorIcon />}
				title="No documents"
				description="Send files to the source of this pipeline that feeds the store, such as its dropper, then press Refresh."
			/>
		);
	} else if (page) {
		content = (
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
						data={page.documents}
						options={GRID_OPTIONS}
						emptyTitle="No documents on this page"
						emptyDescription="The store holds fewer documents than before. Press Previous."
						onRowClick={setOpened}
						onRowActivate={setOpened}
					/>
				</Card>
			</div>
		);
	} else if (!error) content = 'Loading…';

	return (
		<Page
			title={conn.name}
			subtitle={`${conn.storeNodeId} on ${conn.address}`}
			actions={isConnected && (
				<>
					{page && page.total > 0 && <Pager label="Document pages" at={positionOf(page)} size={DOCUMENTS_PER_PAGE} reading={reading} onGo={go} />}
					<Button variant="secondary" disabled={reading} disabledReason="Loading…" onClick={again}>{error ? 'Try again' : 'Refresh'}</Button>
				</>
			)}
		>
			{isConnected ? (
				<div style={styles.body}>
					{error && <Banner variant="error">{error}</Banner>}
					{content}
				</div>
			) : 'Not connected to a server.'}
			{opened && <ChunkDrawer key={opened.object_id} conn={conn} document={opened} onClose={() => setOpened(null)} />}
		</Page>
	);
};

export default DocumentsPage;
