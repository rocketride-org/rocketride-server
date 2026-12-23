// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * ChunkDrawer: one document's chunks, a page at a time, in the shell's record
 * panel. The text of a chunk is what the pipeline stored, so it is shown as it
 * is and never drawn as HTML or Markdown.
 */

import React, { useCallback, useEffect } from 'react';
import type { CSSProperties } from 'react';
import { Banner, Button, DetailPanel, Section } from 'shell';
import { announce } from 'shared/explorer';
import type { ExplorerClient } from 'shared/explorer';
import { CHUNKS_PER_PAGE, readChunks } from '../connect';
import type { ChunkPage, SavedVectorConnection, VectorDocument } from '../connect';
import { Pager, rangeOf, usePagedRead } from './paging';
import type { PagePosition } from './paging';

const styles = {
	body: { flex: 1, minHeight: 0, overflow: 'auto', padding: '16px 24px 24px', fontSize: 13, color: 'var(--rr-text-secondary)' } as CSSProperties,
	note: { marginBottom: 12 } as CSSProperties,
	text: { whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', color: 'var(--rr-text-primary)' } as CSSProperties,
	footer: { display: 'flex', alignItems: 'center', justifyContent: 'flex-end', gap: 12, width: '100%' } as CSSProperties,
};

/** Where a page of chunks sits. */
const positionOf = (page: ChunkPage): PagePosition => ({ offset: page.offset, count: page.chunks.length, total: page.total, hasMore: page.has_more });

/**
 * The drawer of one document. Give it the document's id as its key: another
 * document is another drawer, so nothing of the one before shows in it.
 *
 * @param props.conn - The saved connection.
 * @param props.document - The document's row.
 * @param props.onClose - Closes the drawer.
 */
const ChunkDrawer: React.FC<{ conn: SavedVectorConnection; document: VectorDocument; onClose: () => void }> = ({ conn, document, onClose }) => {
	const { object_id: id, parent } = document;
	const read = useCallback((client: ExplorerClient, offset: number) => readChunks(client, conn, id, offset), [conn, id]);
	const { isConnected, page, error, reading, go, again } = usePagedRead(read);

	useEffect(() => {
		if (page) announce(`Chunks ${rangeOf(positionOf(page))}.`);
	}, [page]);

	let content: React.ReactNode = null;
	if (!isConnected) content = 'Not connected to a server.';
	else if (page) {
		content = (
			<>
				{page.truncated && <div style={styles.note}>This document has more chunks than its store reads: only the first {page.total.toLocaleString()} are shown.</div>}
				{page.chunks.length === 0 && 'No chunks on this page.'}
				{/* A document can repeat a chunk number, so a chunk's place is its key. */}
				{page.chunks.map((chunk, i) => (
					<Section key={i} label={`Chunk ${chunk.chunkId ?? 'without a number'}`}>
						<div style={styles.text}>{chunk.content}</div>
					</Section>
				))}
			</>
		);
	} else if (!error) content = 'Loading…';

	return (
		<DetailPanel
			open
			onClose={onClose}
			title={parent || id}
			subtitle={parent ? id : undefined}
			flushBody
			footer={isConnected && (
				<div style={styles.footer}>
					{page && <Pager label="Chunk pages" at={positionOf(page)} size={CHUNKS_PER_PAGE} reading={reading} onGo={go} />}
					<Button small variant="secondary" disabled={reading} disabledReason="Loading…" onClick={again}>{error ? 'Try again' : 'Refresh'}</Button>
				</div>
			)}
		>
			{/* Each page is a scroller of its own, so it opens at its first chunk; it takes the focus so the keys can scroll it. */}
			<div key={page?.offset ?? 0} role="region" aria-label="Chunks" tabIndex={0} style={styles.body}>
				{isConnected && error && <div style={styles.note}><Banner variant="error">{error}</Banner></div>}
				{content}
			</div>
		</DetailPanel>
	);
};

export default ChunkDrawer;
