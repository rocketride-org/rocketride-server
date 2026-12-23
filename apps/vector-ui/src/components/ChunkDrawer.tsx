// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * ChunkDrawer: one document's chunks, a page at a time, in the shell's record
 * panel. The text of a chunk is what the pipeline stored, so it is shown as it
 * is and never drawn as HTML or Markdown.
 */

import React, { useCallback, useEffect, useRef } from 'react';
import type { CSSProperties } from 'react';
import { Banner, Button, DetailPanel, Section } from 'shell';
import { announce } from 'shared/explorer';
import type { ExplorerClient } from 'shared/explorer';
import { CHUNKS_PER_PAGE, isRefusal, readChunks } from '../connect';
import type { ChunkPage, SavedVectorConnection, VectorDocument } from '../connect';
import { Pager, rangeOf, usePagedRead } from './paging';
import type { PagePosition } from './paging';

const styles = {
	body: { flex: 1, minHeight: 0, overflow: 'auto', padding: '16px 24px 24px', fontSize: 13, color: 'var(--rr-text-secondary)' } as CSSProperties,
	whose: { marginBottom: 12, overflowWrap: 'anywhere' } as CSSProperties,
	note: { marginBottom: 12 } as CSSProperties,
	text: { whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', color: 'var(--rr-text-primary)' } as CSSProperties,
	footer: { display: 'flex', alignItems: 'center', justifyContent: 'flex-end', gap: 12, width: '100%' } as CSSProperties,
};

/** The characters of a title that fit the panel's header beside its close button, which the header would push out. */
const TITLE_LENGTH = 24;

/**
 * A document's name for the panel's header: the last part of its path, or its
 * id, cut in the middle so that a file's ending stays. Only a slash divides a
 * path, as in the folder rail.
 *
 * @param path - The path or the id.
 * @returns The name.
 */
export function titleOf(path: string): string {
	const name = Array.from(path.split('/').filter((part) => part.trim() !== '').at(-1) ?? path);
	return name.length <= TITLE_LENGTH ? name.join('') : `${name.slice(0, 14).join('')}…${name.slice(-9).join('')}`;
}

/** Where a page of chunks sits. */
const positionOf = (page: ChunkPage): PagePosition => ({ offset: page.offset, count: page.chunks.length, total: page.total, hasMore: page.has_more });

/**
 * The drawer of one document. Give it the document's id as its key: another
 * document is another drawer, so nothing of the one before shows in it.
 *
 * @param props.conn - The saved connection.
 * @param props.document - The document's id and path.
 * @param props.onClose - Closes the drawer.
 */
const ChunkDrawer: React.FC<{ conn: SavedVectorConnection; document: Pick<VectorDocument, 'object_id' | 'parent'>; onClose: () => void }> = ({ conn, document, onClose }) => {
	const { object_id: id, parent } = document;
	const read = useCallback((client: ExplorerClient, offset: number) => readChunks(client, conn, id, offset), [conn, id]);
	const { isConnected, page, error, reading, go, again } = usePagedRead(read, isRefusal);
	const body = useRef<HTMLDivElement>(null);

	useEffect(() => {
		if (page) announce(`Chunks ${rangeOf(positionOf(page))}.`);
	}, [page]);

	useEffect(() => {
		// A page that goes takes its Next and Previous along: the focus one of them had stays in the panel.
		const { current } = body;
		if (error && current && current.ownerDocument.activeElement === current.ownerDocument.body) current.focus();
	}, [error]);

	let content: React.ReactNode = null;
	if (!isConnected) content = 'Not connected to a server.';
	else if (page) {
		content = (
			<>
				{page.truncated && <div style={styles.note}>The node stops at {page.total.toLocaleString()} chunks of a document, so this one may have more than are shown here.</div>}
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
			title={titleOf(parent || id)}
			flushBody
			footer={isConnected && (
				<div style={styles.footer}>
					{page && <Pager label="Chunk pages" at={positionOf(page)} size={CHUNKS_PER_PAGE} reading={reading} onGo={go} />}
					<Button small variant="secondary" disabled={reading} disabledReason="Loading…" onClick={again}>{error ? 'Try again' : 'Refresh'}</Button>
				</div>
			)}
		>
			{/* Each page is a scroller of its own, so it opens at its first chunk; it takes the focus so the keys can scroll it. */}
			<div ref={body} key={page?.offset ?? 0} role="region" aria-label={`Chunks of ${parent || id}`} tabIndex={0} style={styles.body}>
				{/* The header has no room for a whole path, and does not wrap one. */}
				<div style={styles.whose}>
					{parent && <div>{parent}</div>}
					<div>Object ID: {id}</div>
				</div>
				{isConnected && error && <div style={styles.note}><Banner variant="error">{error}</Banner></div>}
				{content}
			</div>
		</DetailPanel>
	);
};

export default ChunkDrawer;
